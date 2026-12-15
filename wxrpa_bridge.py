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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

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
last_text = None  # 最近看到的一条文本消息（重连后据此补回断档期间的新消息）
last_send_at = 0.0  # 上一条发出的时间
import os as _os
LAST_TEXT_FILE = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), 'last_text.txt')
HEARTBEAT_FILE = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), 'heartbeat.txt')
PID_FILE = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), 'bridge.pid')
OWN_SENT_FILE = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), 'own_sent.json')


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
        try:
            recent = [it.window_text() for it in fresh_chat_list().children() if it.class_name() == "mmui::ChatTextItemView"][-10:]
        except Exception:
            recent = []
        if text in recent:
            own_sent.append(text)  # 这条是自己发的，轮询读到时跳过
            save_own_sent()
            park_window()
            return
        log(f"send verify failed (attempt {attempt + 1}): {text[:40]!r}")
    raise RuntimeError("send not verified after 3 attempts")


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
    global prev_snapshot, last_text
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
            if (text in ("图片", "[图片]")) or ("image" in (cls or "").lower()):
                threading.Thread(target=_handle_image, args=(cls, text), daemon=True).start()
            else:
                enqueue(f"[{text or '图片或表情'}]", cls)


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
                    if "image" in req:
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

    def do_POST(self):
        path = self.path.split("?")[0]
        if path == "/dwell/send-image":
            receive_image(self, SENDER_ID, send_q)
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
            if not text.strip():
                self._json(200, {"ret": -1, "errmsg": "empty text"})
                return
            req = {"text": text, "ev": threading.Event(), "ok": False}
            send_q.put(req)
            ok = req["ev"].wait(timeout=40)
            self._json(200, {"ret": 0 if (ok and req.get("ok")) else -1, "errmsg": "" if ok else "timeout"})
            return

        if path == "/ilink/bot/getconfig":
            self._json(200, {"ret": 0, "typing_ticket": ""})
            return
        if path == "/ilink/bot/sendtyping":
            self._json(200, {"ret": 0})
            return
        if path == "/ilink/bot/getuploadurl":
            self._json(200, {"ret": 0})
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
