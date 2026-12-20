#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""wxrpa_bridge.py — 把 pyweixin（Windows 微信 UI 自动化）包装成 iLink 端点，喂给 cyberboss 的 weixin 适配器。

v3（不动鼠标）：
  - 所有 UI 操作都在同一个 worker 线程里做（COM 要求）；HTTP 线程只碰队列。
  - 启动时优先 attach 已经开着的 Lucia 独立聊天窗口（不点鼠标）；
    找不到才调 Navigator.open_seperate_dialog_window 开一个（那一下会点鼠标，仅一次）。
  - 收：worker 每 ~0.6s 读 chatList 的 CheckBox 子项（UI 树，不点鼠标），
    新的、发信人是 Lucia 的 → 入队 → cyberboss 的 getupdates 取走。
  - 发：HTTP sendmessage → 发送队列 → worker set_text + hotkey('alt','s')。
"""
from __future__ import annotations

import json
import queue
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pyautogui  # noqa: E402
import comtypes  # noqa: E402
from wxrpa_image import receive_image, send_image

# 自己的 UIA 定位（不再依赖 pyweixin 包）
CHAT_LIST_CRITERIA = {"title": "消息", "control_type": "List"}
INPUT_EDIT_CRITERIA = {"control_type": "Edit", "auto_id": "chat_input_field"}

FRIEND = "Lucia"
SELF_NAME = "Hycia"
SENDER_ID = "o9cq80zBGh4rQ84mhhqscbk1JKHA@im.wechat"  # cyberboss 里原来的 senderId
PORT = 49330
POLL_INTERVAL = 0.6
MIN_SEND_GAP = 0.8  # 两条消息之间至少隔这么久（免得连发太快被吞/太像机器）

cond = threading.Condition()
history: list[dict] = []
next_seq = int(time.time() * 1000)
latest_seq = 0

send_q: "queue.Queue[dict]" = queue.Queue()

dialog = None
chat_list = None
input_edit = None
seen_ids: set = set()
prev_snapshot = None  # 上次读到的整列 [(cls, text)]，按内容对齐去重
own_sent: list = []  # 自己刚发出去的话，读回来时据此跳过
expect_own_voice = 0  # 外部发语音脚本预告：接下来 N 条语音条是自己发的，不入队（避免当成她的消息）
last_text = None  # 最近看到的一条文本消息（重连后据此补回断档期间的新消息）
recent_texts: "deque[str]" = deque(maxlen=64)  # 最近已入队的文本，防止 resync 兜底重复入队
last_send_at = 0.0  # 上一条发出的时间
import os as _os
LAST_TEXT_FILE = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), 'last_text.txt')
HEARTBEAT_FILE = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), 'heartbeat.txt')
PID_FILE = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), 'bridge.pid')
OWN_SENT_FILE = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), 'own_sent.json')
OUTBOX_DIR = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), 'outbox')
_uploads: dict = {}  # iLink 上传模拟：filekey -> {aeskey, path}


def save_own_sent():
    try:
        with open(OWN_SENT_FILE, "w", encoding="utf-8") as f:
            json.dump(own_sent[-50:], f, ensure_ascii=False)
    except Exception:
        pass


def load_own_sent():
    try:
        if _os.path.exists(OWN_SENT_FILE):
            data = json.load(open(OWN_SENT_FILE, encoding="utf-8"))
            if isinstance(data, list):
                own_sent.extend(str(x) for x in data)
    except Exception:
        pass


def beat():
    """worker 每轮写一次心跳；看门狗据此判断 UIA 调用是否卡死。原子写，避免被读到空文件。"""
    try:
        tmp = HEARTBEAT_FILE + ".tmp"
        with open(tmp, "w") as f:
            f.write(f"{time.time():.0f}")
        _os.replace(tmp, HEARTBEAT_FILE)
    except Exception:
        pass


import sys as _sys
try:
    _sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    _sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def log(*a):
    try:
        print(time.strftime("%H:%M:%S"), "[wxrpa-bridge]", *a, flush=True)
    except Exception:
        try:
            print(time.strftime("%H:%M:%S"), "[wxrpa-bridge]", str(a).encode("ascii", "replace").decode(), flush=True)
        except Exception:
            pass


def save_last_text(value):
    global last_text
    last_text = value
    try:
        if value is not None:
            with open(LAST_TEXT_FILE, "w", encoding="utf-8") as f:
                f.write(value)
    except Exception:
        pass


def load_last_text():
    global last_text
    try:
        if _os.path.exists(LAST_TEXT_FILE):
            v = open(LAST_TEXT_FILE, encoding="utf-8").read().strip()
            if v:
                last_text = v
    except Exception:
        pass


def enqueue(text: str, kind: str = "文本"):
    global next_seq, latest_seq
    with cond:
        seq = next_seq
        next_seq += 1
        msg = {
            "message_id": f"rpa-{seq}-{int(time.time() * 1000)}",
            "seq": seq,
            "create_time_ms": int(time.time() * 1000),
            "from_user_id": SENDER_ID,
            "to_user_id": "cyberboss",
            "context_token": "rpa:" + FRIEND,
            "message_type": 1,
            "item_list": [{"type": 1, "text_item": {"text": text}}],
        }
        history.append({"seq": seq, "msg": msg})
        if len(history) > 300:
            del history[: len(history) - 300]
        latest_seq = seq
        cond.notify_all()
    log(f"queued seq={seq} kind={kind} text={text[:50]!r}")


def take_after(cursor: int):
    with cond:
        return [it["msg"] for it in history if it["seq"] > cursor], latest_seq


# ---------------- 以下都只在 worker 线程里调 ----------------

def process_text(text: str):
    if text in own_sent:
        own_sent.remove(text)
        save_own_sent()
        return
    enqueue(text, "文本")
    recent_texts.append(text)


def fresh_chat_list():
    return dialog.child_window(**CHAT_LIST_CRITERIA)


def latest_texts():
    out = []
    for it in fresh_chat_list().children():
        try:
            if it.class_name() == "mmui::ChatTextItemView":
                out.append(it.window_text())
        except Exception:
            pass
    return out


def absorb_after_attach():
    """重连后：把 last_text 之后新出现的消息补回来（COMError 断档期间可能漏掉）。"""
    global last_text
    texts = latest_texts()
    if not texts:
        return
    if last_text is None:
        save_last_text(texts[-1])
        return
    idx = None
    for i in range(len(texts) - 1, -1, -1):
        if texts[i] == last_text:
            idx = i
            break
    if idx is None:
        # 4.1.15 的 UIA 消息列表是虚拟化的：只返回视口内的 item，一条超长消息会占满窗口把旧消息挤出去，
        # 于是 last_text 锚点不在列表里。直接 skip 会把断档期间她发的长消息永久丢掉（2026-12-19 事故），
        # 所以补一次：若最后一条既不是 last_text 也不是自己发过的，就当断档期间的新消息入队。
        t = texts[-1]
        if t != last_text and t not in own_sent:
            log("reattach: anchor missing, take last text=%r" % t[:40])
            process_text(t)
        else:
            log("reattach: last_text not found in list, skip to avoid flood")
    else:
        for t in texts[idx + 1:]:
            process_text(t)
    save_last_text(texts[-1])


def park_window():
    """把 Lucia 独立窗口挪到屏幕外（-4000,-1000）—— 不在屏幕上出现，但 UIA 仍可读/可操作。"""
    try:
        import win32gui, win32con
        h = dialog.handle
        win32gui.ShowWindow(h, win32con.SW_RESTORE)  # 最小化会读不到完整列表，恢复成普通窗口再挪走
        win32gui.SetWindowPos(h, 0, -4000, 100, 760, 820, win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE)
    except Exception as e:
        log("park_window failed:", repr(e)[:120])


def _attach(w):
    global dialog, chat_list, input_edit, seen_ids
    cl = w.child_window(**CHAT_LIST_CRITERIA)
    ed = w.child_window(**INPUT_EDIT_CRITERIA)
    seen_ids = set()
    for it in cl.children():
        seen_ids.add(it.element_info.runtime_id)
    dialog, chat_list, input_edit = w, cl, ed
    log(f"attached, baseline {len(seen_ids)} items")
    park_window()


def open_dialog():
    # 只有在完全找不到 Lucia 窗口时才会走这里；pyweixin 只作为可选后备
    from pyweixin.WeChatTools import Navigator
    w = Navigator.open_seperate_dialog_window(friend=FRIEND, select=False, window_minimize=False, close_weixin=False)
    _attach(w)


def acquire_existing() -> bool:
    global dialog
    try:
        import win32gui
        from pywinauto import Desktop
        hits = []

        def cb(h, _):
            try:
                if win32gui.IsWindowVisible(h) and win32gui.GetWindowText(h) == FRIEND:
                    hits.append(h)
            except Exception:
                pass

        win32gui.EnumWindows(cb, None)
        if not hits:
            return False
        w = Desktop(backend="uia").window(handle=hits[0])
        _attach(w)
        return True
    except Exception as e:
        log("acquire_existing failed:", repr(e)[:160])
        return False


def do_send(text: str):
    if dialog is None:
        raise RuntimeError("no dialog")
    fresh_chat_list().children()  # 确认窗口还能读
    for attempt in range(3):
        dialog.set_focus()
        time.sleep(0.2)
        input_edit.set_text(text)
        time.sleep(0.2)
        pyautogui.hotkey("alt", "s")
        time.sleep(0.5)
        # 验证：聊天列表的最后几条里有没有这句（没有=按键被吞了/没发出去）
        # 4.1.15 起：带换行的长消息会被微信拆成每行一个 ChatTextItemView —— 整段永远匹配不上，
        # 必须按行检查（否则 verify 永远失败 → 重试 3 遍 = 重复发送，且自己的话被当成她的消息，2026-12-18 事故）。
        try:
            recent = [it.window_text() for it in fresh_chat_list().children() if it.class_name() == "mmui::ChatTextItemView"][-16:]
        except Exception:
            recent = []
        lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
        visible = bool(lines) and all(any(ln in r for r in recent) for ln in lines)
        if visible:
            # 发完立即把当前整列设为 baseline：自己刚发的东西（无论被拆成什么）都不再当她的新消息。
            # own_sent / last_text 仍要按「行」记：桥被 watchdog 重启后 absorb_after_attach 走 process_text
            # 靠 own_sent 认自己的话；watchdog 的抽查靠 last_text 和窗口最后一条比对（不更新会被误判 blind 重启）。
            for ln in lines:
                if ln not in own_sent:
                    own_sent.append(ln)
            if text not in own_sent:
                own_sent.append(text)
            save_own_sent()
            global prev_snapshot
            try:
                prev_snapshot = take_snapshot()
            except Exception:
                pass
            # last_text 必须 = watchdog 独立 probe 读到的「窗口最后一条 ChatTextItemView 的文本」，
            # 否则 watchdog 每 60s 判一次 mismatch、两次就误重启桥（2026-12-18 23:00 起连环重启）。
            try:
                _vis = [it.window_text() for it in fresh_chat_list().children() if it.class_name() == "mmui::ChatTextItemView"]
                if _vis:
                    save_last_text(_vis[-1])
            except Exception:
                pass
            park_window()
            return
        log(f"send verify failed (attempt {attempt + 1}): {text[:40]!r}")
    raise RuntimeError("send not verified after 3 attempts")


def _set_file_clipboard(paths):
    """把文件放进剪贴板（CF_HDROP），供 Ctrl+V 粘贴到微信输入框。"""
    import ctypes as C
    import win32clipboard as wc

    class DROPFILES(C.Structure):
        _fields_ = [("pFiles", C.c_uint), ("x", C.c_long), ("y", C.c_long), ("fNC", C.c_int), ("fWide", C.c_bool)]

    df = DROPFILES()
    df.pFiles = C.sizeof(DROPFILES)
    df.fWide = True
    files = "\0".join(p.replace("/", "\\") for p in paths)
    data = files.encode("utf-16-le") + b"\0\0"
    wc.OpenClipboard()
    try:
        wc.EmptyClipboard()
        wc.SetClipboardData(wc.CF_HDROP, bytes(df) + data)
    finally:
        wc.CloseClipboard()


def do_send_file(path: str, fname: str = None):
    """剪贴板贴文件进微信输入框，Alt+S 发送，验证列表里出现文件名。"""
    if dialog is None:
        raise RuntimeError("no dialog")
    fname = fname or _os.path.basename(path)
    fresh_chat_list().children()
    _set_file_clipboard([path])
    dialog.set_focus()
    time.sleep(0.25)
    input_edit.set_focus()
    time.sleep(0.1)
    pyautogui.hotkey("ctrl", "v")
    time.sleep(0.8)
    pyautogui.hotkey("alt", "s")
    for _ in range(15):
        time.sleep(0.4)
        try:
            texts = [it.window_text() for it in fresh_chat_list().children()]
        except Exception:
            texts = []
        if any((fname in t) and ("文件" in t) for t in texts):
            own_sent.append("FILE:" + fname)
            save_own_sent()
            park_window()
            return
    raise RuntimeError("file send not verified: " + fname)


_diag = {"at": 0.0, "n": 0, "tail": []}


def take_snapshot():
    """整列 (cls, text)；按内容对齐去重（runtime_id 值域窄会撞号，不能当唯一键）。"""
    out = []
    for it in fresh_chat_list().children():
        try:
            out.append((it.class_name(), it.window_text()))
        except Exception:
            out.append((None, None))
    return out


def read_new():
    global prev_snapshot, last_text, expect_own_voice, _plain_sticker
    snap = take_snapshot()
    _diag["at"] = time.time()
    _diag["n"] = len(snap)
    _diag["tail"] = [t for _, t in snap[-3:]]
    prev = prev_snapshot
    prev_snapshot = snap
    if prev is None:
        return  # 首次：整列当 baseline
    k = 0
    for kk in range(min(len(prev), len(snap)), 0, -1):
        if prev[len(prev) - kk:] == snap[:kk]:
            k = kk
            break
    if k == 0 and prev:
        # 兜底：在 snap 里找 last_text 的最后出现位置
        idx = None
        if last_text is not None:
            for i in range(len(snap) - 1, -1, -1):
                if snap[i][0] == "mmui::ChatTextItemView" and snap[i][1] == last_text:
                    idx = i
                    break
        if idx is None:
            # 视口里只剩 1~N 条对不上的（长消息把旧消息挤出虚拟列表）。整列丢弃会把她的新消息吞掉，
            # 改成只兜底看一眼最后一条文本：不是 last_text、不是自己发过的、最近没入过队 → 当新消息。
            texts = [t for c, t in snap if c == "mmui::ChatTextItemView"]
            if texts and texts[-1] != last_text and texts[-1] not in own_sent:
                log("snapshot no overlap & no anchor, take last text=%r" % texts[-1][:40])
                process_text(texts[-1])
                save_last_text(texts[-1])
            else:
                log("snapshot no overlap & no anchor, resync baseline n=%d" % len(snap))
            return
        k = idx + 1
    for cls, text in snap[k:]:
        if cls is None:
            continue
        if cls == "mmui::ChatTextItemView":
            process_text(text)
            save_last_text(text)
        elif cls == "mmui::ChatItemView":
            continue  # 时间分割行
        else:
            # 图片 / 表情包 / 文件等非文字消息
            log(f"non-text item cls={cls} text={text!r}")
            if ('语音' in (text or '')) and expect_own_voice > 0:
                expect_own_voice -= 1
                log("skip own voice item:", text)
                continue
            if text.startswith("动画表情"):
                if text.strip() == "动画表情":
                    # 4.1.15 表情包先以无标签占位出现、随后变成「动画表情 [标签]」，
                    # 两次都被快照当新 item → 同一个表情入队两遍（2026-12-19 00:03）。
                    # 占位版先压着，等带标签的版本；万一一直没有标签，worker 里超时兜底。
                    _plain_sticker = (cls, time.time())
                    log("sticker placeholder, wait for tag")
                else:
                    _plain_sticker = None
                    threading.Thread(target=_handle_sticker, args=(cls, text), daemon=True).start()
            elif cls == "mmui::ChatBubbleItemView" and text.startswith("文件"):
                _handle_file_item(text)
            elif (text in ("图片", "[图片]")) or ("image" in (cls or "").lower()):
                threading.Thread(target=_handle_image, args=(cls, text), daemon=True).start()
            else:
                enqueue(f"[{text or '图片或表情'}]", cls)


_plain_sticker = None  # (cls, ts)：只有「动画表情」没标签的占位 item，等标签或超时处理


def _flush_plain_sticker():
    global _plain_sticker
    if _plain_sticker and time.time() - _plain_sticker[1] >= 3.0:
        cls, _ = _plain_sticker
        _plain_sticker = None
        log("sticker placeholder timeout, handle plain")
        threading.Thread(target=_handle_sticker, args=(cls, "动画表情"), daemon=True).start()


def _handle_sticker(cls, text):
    """收到表情包：等新的表情缓存文件 → 解密 → 识图 → 描述入队。"""
    trigger = time.time()
    tag = text.replace("动画表情", "").strip()
    label = f"（微信标签：{tag}）" if tag else ""
    try:
        import wxrpa_media
        caption = wxrpa_media.caption_newest_emoticon(trigger)
        if caption:
            enqueue(f"[她发了一个表情包{label}，画面内容：{caption}]", "表情包识图")
            return
    except Exception as e:
        log("sticker caption err:", repr(e)[:200])
    enqueue(f"[{text}]", cls)


def _handle_file_item(text):
    """文件消息：UIA 文本会反复变（对方上传中→未下载→下载中→最终文件名），只在就绪时入队一次。"""
    parts = [ln.strip() for ln in text.split("\n") if ln.strip()]
    name = parts[1] if len(parts) >= 2 else "未知文件"
    status = " ".join(parts[2:])
    if any(k in status for k in ("上传中", "未下载", "下载中", "进度")):
        return  # 还没就绪
    if ("FILE:" + name) in own_sent:
        own_sent.remove("FILE:" + name)
        save_own_sent()
        return
    enqueue(f"[她发来一个文件：{name}]", "文件")


def _handle_image(cls, text):
    """收到图片：等 .dat 落盘 → 解密 → 识图 → 把文字描述当她的消息入队。"""
    trigger = time.time()
    try:
        import wxrpa_media
        caption = wxrpa_media.caption_newest_image(trigger)
        if caption:
            enqueue("[她发了一张图片，图片内容：" + caption + "]", "图片识图")
            return
    except Exception as e:
        log("image caption err:", repr(e)[:200])
    enqueue(f"[{text or '图片或表情'}]", cls)


def worker():
    global last_send_at, prev_snapshot
    comtypes.CoInitialize()
    beat()
    try:
        load_last_text()
        load_own_sent()
        if not acquire_existing():
            try:
                open_dialog()
            except Exception as e:
                log("initial open failed:", repr(e)[:160])
        absorb_after_attach()
        prev_snapshot = take_snapshot()
    except Exception as e:
        log("initial attach error:", repr(e)[:160])

    while True:
        beat()
        try:
            # 1) 先把待发的发掉
            while True:
                try:
                    req = send_q.get_nowait()
                except queue.Empty:
                    break
                try:
                    gap = MIN_SEND_GAP - (time.time() - last_send_at)
                    if gap > 0:
                        time.sleep(gap)
                    if "file" in req:
                        fpath, fname = req["file"]
                        do_send_file(fpath, fname)
                        log("file sent:", fname[:60])
                    elif "image" in req:
                        send_image(dialog, chat_list, input_edit, req["image"], req["mime"], seen_ids, park_window)
                        log("image sent")
                        prev_snapshot = take_snapshot()  # 自己发的图别当成她发来的
                    else:
                        do_send(req["text"])
                        log("sent:", req["text"][:60].replace("\n", " "))
                    last_send_at = time.time()
                    req["ok"] = True
                except Exception as e:
                    req["ok"] = False
                    log("send error:", repr(e)[:200])
                req["ev"].set()
            beat()
            # 2) 读新消息
            if dialog is None:
                if not acquire_existing():
                    open_dialog()
            else:
                read_new()
        except Exception as e:
            log("worker err:", repr(e)[:160])
            time.sleep(0.5)
            try:
                if not acquire_existing():
                    open_dialog()
                absorb_after_attach()
                prev_snapshot = take_snapshot()
            except Exception as e2:
                log("re-attach failed:", repr(e2)[:160])
                time.sleep(2)
        _flush_plain_sticker()
        time.sleep(POLL_INTERVAL)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _json(self, code: int, payload: dict):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            return json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            return {}

    def _handle_upload(self):
        """/dwell/upload?filekey=xxx —— 模拟 iLink CDN 上传：接 AES-ECB 密文，解密后存文件。"""
        from Crypto.Cipher import AES
        q = parse_qs(urlparse(self.path).query)
        filekey = (q.get("filekey") or [""])[0]
        meta = _uploads.get(filekey)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        raw = self.rfile.read(length) if length else b""
        if not meta or not raw:
            self._json(400, {"ret": -1, "errmsg": "unknown upload"})
            return
        try:
            key = bytes.fromhex(meta["aeskey"])[:16]
            dec = AES.new(key, AES.MODE_ECB).decrypt(raw)
            pad = dec[-1]
            if 1 <= pad <= 16 and dec[-pad:] == bytes([pad]) * pad:
                dec = dec[:-pad]
            _os.makedirs(OUTBOX_DIR, exist_ok=True)
            path = _os.path.join(OUTBOX_DIR, filekey + ".bin")
            with open(path, "wb") as f:
                f.write(dec)
            meta["path"] = path
        except Exception as e:
            log("upload decrypt failed:", repr(e)[:120])
            self._json(400, {"ret": -1, "errmsg": "decrypt failed"})
            return
        log("upload received: filekey=%s size=%d" % (filekey[:12], len(dec)))
        body = b"ok"
        self.send_response(200)
        self.send_header("x-encrypted-param", filekey)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        global expect_own_voice
        path = self.path.split("?")[0]
        if path == "/internal/expect-own-voice":
            body = self._read_body()
            expect_own_voice += max(1, int(body.get("count") or 1))
            return self._json(200, {"ok": True, "expect_own_voice": expect_own_voice})
        if path == "/dwell/send-image":
            receive_image(self, SENDER_ID, send_q)
            return
        if path == "/dwell/upload":
            self._handle_upload()
            return
        body = self._read_body()

        if path == "/ilink/bot/getupdates":
            buf = str(body.get("get_updates_buf") or "0")
            cursor = int(buf) if buf.isdigit() else 0
            deadline = time.time() + 25
            msgs, latest = take_after(cursor)
            while not msgs and time.time() < deadline:
                with cond:
                    cond.wait(timeout=min(1.0, max(0.05, deadline - time.time())))
                msgs, latest = take_after(cursor)
            self._json(200, {"ret": 0, "msgs": msgs, "get_updates_buf": str(latest)})
            return

        if path == "/ilink/bot/sendmessage":
            msg = body.get("msg") or {}
            items = msg.get("item_list") or []
            text = "".join(
                str((it.get("text_item") or {}).get("text") or "")
                for it in items
                if int(it.get("type") or 0) == 1
            )
            if text.strip():
                req = {"text": text, "ev": threading.Event(), "ok": False}
                send_q.put(req)
                ok = req["ev"].wait(timeout=40)
                self._json(200, {"ret": 0 if (ok and req.get("ok")) else -1, "errmsg": "" if ok else "timeout"})
                return
            # 媒体消息：文件(type 4) / 图片(type 2) —— 走上面 /dwell/upload 接住的本地文件
            for it in items:
                t = int(it.get("type") or 0)
                if t == 4:
                    fi = it.get("file_item") or {}
                    qparam = str(((fi.get("media") or {}).get("encrypt_query_param") or ""))
                    fname = str(fi.get("file_name") or "file")
                    meta = _uploads.get(qparam)
                    if not meta or not meta.get("path") or not _os.path.exists(meta["path"]):
                        self._json(200, {"ret": -1, "errmsg": "file not uploaded"})
                        return
                    import shutil
                    dst_dir = _os.path.join(OUTBOX_DIR, qparam)
                    _os.makedirs(dst_dir, exist_ok=True)
                    dst = _os.path.join(dst_dir, _os.path.basename(fname) or "file")
                    try:
                        shutil.copyfile(meta["path"], dst)
                    except OSError:
                        dst = meta["path"]
                    req = {"file": (dst, fname), "ev": threading.Event(), "ok": False}
                    send_q.put(req)
                    ok = req["ev"].wait(timeout=120)
                    self._json(200, {"ret": 0 if (ok and req.get("ok")) else -1, "errmsg": "" if ok else "timeout"})
                    return
                if t == 2:
                    ii = it.get("image_item") or {}
                    qparam = str(((ii.get("media") or {}).get("encrypt_query_param") or ""))
                    meta = _uploads.get(qparam)
                    if not meta or not meta.get("path") or not _os.path.exists(meta["path"]):
                        self._json(200, {"ret": -1, "errmsg": "image not uploaded"})
                        return
                    data = open(meta["path"], "rb").read()
                    mime = "png" if data[:4] == b"\x89PNG" else ("webp" if data[:4] == b"RIFF" else "jpeg")
                    req = {"image": data, "mime": mime, "ev": threading.Event(), "ok": False}
                    send_q.put(req)
                    ok = req["ev"].wait(timeout=90)
                    self._json(200, {"ret": 0 if (ok and req.get("ok")) else -1, "errmsg": "" if ok else "timeout"})
                    return
            self._json(200, {"ret": -1, "errmsg": "empty text"})
            return

        if path == "/ilink/bot/getconfig":
            self._json(200, {"ret": 0, "typing_ticket": ""})
            return
        if path == "/ilink/bot/sendtyping":
            self._json(200, {"ret": 0})
            return
        if path == "/ilink/bot/getuploadurl":
            filekey = str(body.get("filekey") or "")
            aeskey = str(body.get("aeskey") or "")
            if not filekey or len(aeskey) != 32:
                self._json(200, {"ret": -1, "errmsg": "bad upload request"})
                return
            _uploads[filekey] = {"aeskey": aeskey, "media_type": int(body.get("media_type") or 0), "path": None}
            self._json(200, {"ret": 0,
                             "upload_full_url": "http://127.0.0.1:%d/dwell/upload?filekey=%s" % (PORT, filekey),
                             "upload_param": filekey})
            return

        self._json(404, {"ret": -1, "errmsg": "not found"})

    def do_GET(self):
        self._json(200, {"ok": True, "service": "wxrpa-bridge", "friend": FRIEND, "attached": dialog is not None,
                         "diag": _diag, "last_text": last_text, "heartbeat": time.time()})


def main():
    try:
        with open(PID_FILE, "w") as f:
            f.write(str(_os.getpid()))
    except Exception:
        pass
    t = threading.Thread(target=worker, daemon=True)
    t.start()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    log(f"iLink emulation listening on 127.0.0.1:{PORT}, friend={FRIEND}")
    server.serve_forever()


if __name__ == "__main__":
    main()
