#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""wxrpa_media.py — 读微信 4.x 本地图片（V2 .dat 解密）并调用现有识图。

V2 .dat 结构: [6B 07 08 V2 08 07] [4B aes_size LE] [4B xor_size LE] [1B pad]
              [aligned_aes_size AES-128-ECB] [raw] [xor_size 单字节 XOR]
AES key 是 16 字节 ASCII，登录后驻留 Weixin.exe 进程内存 → 扫内存找到后缓存到 image_aes_key.txt。
XOR key 默认 0x88，可从 _t.dat 末尾 FF D9 反推。
"""
import ctypes
import glob
import os
import re
import struct
import subprocess
import sys
import threading
import time
from ctypes import wintypes

from Crypto.Cipher import AES
from Crypto.Util import Padding

HERE = os.path.dirname(os.path.abspath(__file__))
WECHAT_ROOT = r"D:\微信\xwechat_files"
KEY_FILE = os.path.join(HERE, "image_aes_key.txt")
EMOTICON_KEY_FILE = os.path.join(HERE, "emoticon_key.txt")
EMOTICON_GLOB = os.path.join(WECHAT_ROOT, "*", "cache", "*", "Emoticon", "*", "*")
MEDIA_DIR = os.path.join(HERE, "media")
DESCRIBE_SCRIPT = os.environ.get("WXRPA_DESCRIBE_SCRIPT") or os.path.join(HERE, "describe_image.py")

V2_MAGIC = b"\x07\x08V2\x08\x07"
V1_MAGIC = b"\x07\x08V1\x08\x07"
V1_KEY = b"cfcd208495d565ef"

_claim_lock = threading.Lock()
_claimed_files = set()  # 已经被某个图片消息认领过的文件（连发多图时防串）

RE_KEY32 = re.compile(rb"(?<![a-zA-Z0-9])[a-zA-Z0-9]{32}(?![a-zA-Z0-9])")
RE_KEY16 = re.compile(rb"(?<![a-zA-Z0-9])[a-zA-Z0-9]{16}(?![a-zA-Z0-9])")

PROCESS_VM_READ = 0x0010
PROCESS_QUERY_INFORMATION = 0x0400
MEM_COMMIT = 0x1000
PAGE_NOACCESS = 0x01
PAGE_GUARD = 0x100

kernel32 = ctypes.windll.kernel32


class MEMORY_BASIC_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_void_p),
        ("AllocationBase", ctypes.c_void_p),
        ("AllocationProtect", wintypes.DWORD),
        ("RegionSize", ctypes.c_size_t),
        ("State", wintypes.DWORD),
        ("Protect", wintypes.DWORD),
        ("Type", wintypes.DWORD),
    ]


def _log(*a):
    try:
        print(time.strftime("%H:%M:%S"), "[wxrpa-media]", *a, flush=True)
    except Exception:
        pass


# ---------------- 找 .dat ----------------

def all_image_dats():
    pat = os.path.join(WECHAT_ROOT, "*", "msg", "attach", "*", "*", "Img", "*.dat")
    return glob.glob(pat)


def newest_main_dat(after_ts=None):
    """最新的主图 .dat（排除 _t 缩略图 / _h 高清图? _h 与主图同大，排除; 优先非 _）"""
    best = None
    for p in all_image_dats():
        base = os.path.basename(p)
        if base.endswith("_t.dat"):
            continue
        try:
            mt = os.path.getmtime(p)
            sz = os.path.getsize(p)
        except OSError:
            continue
        if after_ts is not None and mt < after_ts:
            continue
        if best is None or mt > best[0]:
            best = (mt, sz, p)
    return best[2] if best else None


def newest_image_for_trigger(trigger_ts, exclude=None):
    """她发图后找对应的主图 .dat。
    微信按 md5 去重：同一张图（比如头像）不会再落新主文件，mtime 是旧的，
    但 _t.dat 缩略图的时间是新的 —— 从 _t.dat 反推主图路径。"""
    cands = []
    for p in all_image_dats():
        if not p.endswith("_t.dat"):
            continue
        try:
            mt = os.path.getmtime(p)
        except OSError:
            continue
        if mt >= trigger_ts - 15:
            main = p[:-6] + ".dat"
            if os.path.exists(main) and not (exclude and main in exclude):
                cands.append((mt, main))
    if cands:
        cands.sort(reverse=True)
        return cands[0][1]
    p = newest_main_dat(after_ts=trigger_ts - 15)
    if p and exclude and p in exclude:
        return None
    return p


# ---------------- 解密 ----------------

def _detect_fmt(dec: bytes):
    if dec[:3] == b"\xff\xd8\xff":
        return "jpg"
    if dec[:4] == b"\x89PNG":
        return "png"
    if dec[:4] == b"RIFF":
        return "webp"
    if dec[:4] == b"wxgf":
        return "wxgf"
    if dec[:3] == b"GIF":
        return "gif"
    return None


def derive_xor_key():
    """从最近 _t.dat 的结尾 FF D9 反推单字节 XOR key。"""
    counts = {}
    ts = [p for p in all_image_dats() if p.endswith("_t.dat")]
    ts = sorted(ts, key=os.path.getmtime, reverse=True)[:12]
    for f in ts:
        try:
            sz = os.path.getsize(f)
            with open(f, "rb") as fp:
                head = fp.read(6)
                fp.seek(sz - 2)
                tail = fp.read(2)
            if head == V2_MAGIC and len(tail) == 2:
                k = tail[0] ^ 0xFF
                if (tail[1] ^ 0xD9) == k:
                    counts[k] = counts.get(k, 0) + 1
        except OSError:
            continue
    if counts:
        return max(counts, key=counts.get)
    return 0x88


def decrypt_dat(dat_path, aes_key: bytes, xor_key=None):
    """→ (明文 bytes, fmt) 或 (None, None)"""
    try:
        data = open(dat_path, "rb").read()
    except OSError:
        return None, None
    if len(data) < 15:
        return None, None
    sig = data[:6]
    if sig == V1_MAGIC:
        aes_key = V1_KEY
    elif sig != V2_MAGIC:
        return None, None
    aes_size, xor_size = struct.unpack_from("<LL", data, 6)
    aligned = ((aes_size // 16) + 1) * 16
    if 15 + aligned > len(data):
        return None, None
    try:
        cipher = AES.new(aes_key[:16], AES.MODE_ECB)
        dec_aes = Padding.unpad(cipher.decrypt(data[15:15 + aligned]), AES.block_size)
    except (ValueError, KeyError):
        return None, None
    raw_end = len(data) - xor_size
    raw = data[15 + aligned:raw_end] if 15 + aligned < raw_end else b""
    xk = derive_xor_key() if xor_key is None else xor_key
    dec_xor = bytes(b ^ xk for b in data[raw_end:])
    dec = dec_aes + raw + dec_xor
    fmt = _detect_fmt(dec[:16])
    return (dec, fmt) if fmt else (None, None)


# ---------------- AES key：从微信进程内存扫 ----------------

def _weixin_pids():
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Weixin.exe", "/FO", "CSV", "/NH"],
                         capture_output=True, text=True, errors="replace").stdout
    pids = []
    for line in out.strip().splitlines():
        parts = line.strip('"').split('","')
        if len(parts) >= 2 and parts[0].lower() == "weixin.exe":
            try:
                pids.append(int(parts[1]))
            except ValueError:
                pass
    return pids


def _try_key(key: bytes, ciphertext: bytes):
    try:
        dec = AES.new(key[:16], AES.MODE_ECB).decrypt(ciphertext)
    except Exception:
        return None
    return _detect_fmt(dec)


def _scan_pid(pid, sample):
    access = PROCESS_VM_READ | PROCESS_QUERY_INFORMATION
    h = kernel32.OpenProcess(access, False, pid)
    if not h:
        return None
    try:
        regions = []
        addr = 0
        mbi = MEMORY_BASIC_INFORMATION()
        while addr < 0x7FFFFFFFFFFF:
            r = kernel32.VirtualQueryEx(h, ctypes.c_void_p(addr), ctypes.byref(mbi), ctypes.sizeof(mbi))
            if not r:
                break
            if (mbi.State == MEM_COMMIT and mbi.Protect != PAGE_NOACCESS
                    and (mbi.Protect & PAGE_GUARD) == 0 and mbi.RegionSize <= 50 * 1024 * 1024):
                regions.append((mbi.BaseAddress, mbi.RegionSize, mbi.Protect))
            nxt = addr + mbi.RegionSize
            if nxt <= addr:
                break
            addr = nxt
        # 先只扫可写区域（key 字符串几乎总在堆上）
        rw = [r for r in regions if (r[2] & 0xCC) != 0]
        for group in (rw, regions):
            for base, size, _p in group:
                buf = ctypes.create_string_buffer(size)
                got = ctypes.c_size_t(0)
                if not kernel32.ReadProcessMemory(h, ctypes.c_void_p(base), buf, size, ctypes.byref(got)):
                    continue
                data = buf.raw[:got.value]
                for m in RE_KEY32.finditer(data):
                    kb = m.group()
                    if _try_key(kb[:16], sample):
                        return kb[:16]
                    if _try_key(kb, sample):
                        return kb
                for m in RE_KEY16.finditer(data):
                    kb = m.group()
                    if _try_key(kb, sample):
                        return kb
            if group is rw:
                pass
        return None
    finally:
        kernel32.CloseHandle(h)


_cached_key = None


def _newest_v2_sample():
    """最新落盘的 V2 dat（含 _t 缩略图）的 AES 密文样本 —— 跟当前登录的 key 匹配。"""
    items = []
    for p in all_image_dats():
        try:
            items.append((os.path.getmtime(p), p))
        except OSError:
            continue
    items.sort(reverse=True)
    for _mt, p in items[:20]:
        try:
            head = open(p, "rb").read(64)
        except OSError:
            continue
        if head[:6] == V2_MAGIC and len(head) >= 31:
            return head[15:31], p
    return None, None


def find_aes_key(force=False):
    """返回 16 字节 AES key（bytes）或 None。先查缓存文件，不行就扫内存。"""
    global _cached_key
    if _cached_key and not force:
        return _cached_key
    sample, sample_path = _newest_v2_sample()
    if not sample:
        return None

    # 1) 缓存文件
    try:
        if os.path.exists(KEY_FILE):
            k = open(KEY_FILE, "rb").read().strip()
            if len(k) >= 16 and _try_key(k[:16], sample):
                _cached_key = k[:16]
                return _cached_key
    except OSError:
        pass

    # 2) 扫微信进程内存
    for pid in _weixin_pids():
        k = _scan_pid(pid, sample)
        if k:
            _cached_key = k
            try:
                with open(KEY_FILE, "wb") as f:
                    f.write(k)
            except OSError:
                pass
            _log("aes key found from pid", pid)
            return k
    return None


# ---------------- 识图 ----------------

def describe_image(path: str, ocr=False):
    """调用识图脚本（默认同目录 describe_image.py）→ 文字描述"""
    if not os.path.exists(DESCRIBE_SCRIPT):
        _log("describe_image: script not found:", DESCRIBE_SCRIPT)
        return None
    try:
        r = subprocess.run([sys.executable, DESCRIBE_SCRIPT, path, "--engine", "deepseek", "--compact"]
                           + (["--ocr"] if ocr else []),
                           capture_output=True, timeout=120)
        if r.returncode != 0:
            _log("describe_image failed rc=", r.returncode, (r.stderr or b"")[-300:])
            return None
        out = r.stdout.decode("utf-8", "replace").strip()
        if not out or "data:image/" in out or ";base64," in out:
            return None
        return out
    except Exception as e:
        _log("describe_image err:", repr(e)[:200])
        return None


def newest_image_temp(trigger_ts, wait_s=12.0):
    """微信收到 wxgf 图时会在 cache/*/Message/*/ImageTemp/*_mid_temp_convert 留一份明文。
    → 最新一个文件路径 或 None。"""
    pat = os.path.join(WECHAT_ROOT, "*", "cache", "*", "Message", "*", "ImageTemp", "*")
    deadline = time.time() + wait_s
    while time.time() < deadline:
        cands = []
        for p in glob.glob(pat):
            try:
                mt = os.path.getmtime(p)
            except OSError:
                continue
            if os.path.isfile(p) and mt >= trigger_ts - 15:
                cands.append((mt, p))
        if cands:
            cands.sort(reverse=True)
            return cands[0][1]
        time.sleep(0.4)
    return None


def wxgf_bytes_to_jpeg(data):
    """wxgf (微信 HEVC 容器) → 抽 HEVC 流 → ffmpeg 解码 → 选非白帧 → jpg 路径（失败 None）。"""
    if not data or data[:4] != b"wxgf":
        return None
    j = data.find(b"\x00\x00\x00\x01\x40\x01")  # VPS NAL 起点
    if j < 0:
        return None
    try:
        os.makedirs(MEDIA_DIR, exist_ok=True)
    except OSError:
        pass
    hevc = os.path.join(MEDIA_DIR, "tmp-%d.hevc" % int(time.time() * 1000))
    jpg = hevc[:-5] + ".jpg"
    pattern = hevc[:-5] + "-f%02d.png"
    try:
        with open(hevc, "wb") as f:
            f.write(data[j:])
        r = subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "hevc", "-i", hevc, "-frames:v", "4", pattern],
            capture_output=True, timeout=60,
        )
        frames = sorted(glob.glob(hevc[:-5] + "-f*.png"))
        if r.returncode != 0 or not frames:
            _log("ffmpeg hevc decode failed rc=", r.returncode, (r.stderr or b"")[-200:])
            return None
        # 从剪贴板粘贴发出的图，微信转的 HEVC 第一帧可能是白帧、第二帧才是画面（2026-12-16 实证）；
        # 取第一个非白帧，全白就退回第一帧。
        chosen = None
        try:
            from PIL import Image
            for path in frames:
                try:
                    with Image.open(path) as im:
                        px = list(im.convert("L").resize((8, 8)).getdata())
                    if sum(px) / len(px) < 250:
                        chosen = path
                        break
                except Exception:
                    continue
        except Exception:
            chosen = None
        if not chosen:
            chosen = frames[0]
        os.replace(chosen, jpg)
        return jpg
    except Exception as e:
        _log("wxgf decode err:", repr(e)[:150])
        return None
    finally:
        try:
            os.remove(hevc)
        except OSError:
            pass
        for path in glob.glob(hevc[:-5] + "-f*.png"):
            try:
                os.remove(path)
            except OSError:
                pass


def wxgf_to_jpeg(wxgf_path):
    try:
        return wxgf_bytes_to_jpeg(open(wxgf_path, "rb").read())
    except OSError:
        return None


def _newest_temp_once(trigger_ts, exclude=None):
    pat = os.path.join(WECHAT_ROOT, "*", "cache", "*", "Message", "*", "ImageTemp", "*")
    cands = []
    for p in glob.glob(pat):
        try:
            mt = os.path.getmtime(p)
        except OSError:
            continue
        if os.path.isfile(p) and mt >= trigger_ts - 15 and not (exclude and p in exclude):
            cands.append((mt, p))
    if cands:
        cands.sort(reverse=True)
        return cands[0][1]
    return None


def _caption_from_decrypted(dec, fmt):
    if fmt == "wxgf":
        jpg = wxgf_bytes_to_jpeg(dec)
        if not jpg:
            return None
        return describe_image(jpg)
    try:
        os.makedirs(MEDIA_DIR, exist_ok=True)
    except OSError:
        pass
    out = os.path.join(MEDIA_DIR, "img-%d.%s" % (int(time.time()), fmt))
    try:
        with open(out, "wb") as f:
            f.write(dec)
    except OSError as e:
        _log("write decrypted failed:", repr(e)[:100])
        return None
    _log("decrypted ->", out, len(dec))
    return describe_image(out)


def caption_newest_image(trigger_ts: float, wait_s: float = 12.0):
    """聊天里出现一条图片消息后调用：等图落盘（明文 temp 或 .dat 任一），
    优先走已缓存的 AES key 解 .dat（含 wxgf → ffmpeg 转帧）→ 识图；拿不到 key 再试明文 temp。"""
    deadline = time.time() + wait_s
    tmp = p = None
    while time.time() < deadline:
        with _claim_lock:
            p = newest_image_for_trigger(trigger_ts, exclude=_claimed_files)
            tmp = _newest_temp_once(trigger_ts, exclude=_claimed_files)
        if p:
            key = find_aes_key()  # 有缓存立刻返回；没有会慢（扫内存）
            if key:
                break
        if tmp:
            break
        time.sleep(0.4)
    with _claim_lock:
        if p:
            _claimed_files.add(p)
        if tmp:
            _claimed_files.add(tmp)

    # A: .dat 解密（有 key 时最快最稳）
    if p:
        key = find_aes_key()
        if key:
            _log("dat:", p, os.path.getsize(p))
            dec, fmt = decrypt_dat(p, key)
            if dec is None:
                _log("decrypt failed with cached key, rescan")
                key = find_aes_key(force=True)
                if key:
                    dec, fmt = decrypt_dat(p, key)
            if dec is not None:
                cap = _caption_from_decrypted(dec, fmt)
                if cap:
                    return cap
        else:
            _log("no aes key")

    # B: 明文 wxgf 临时文件
    if tmp:
        _log("image temp:", tmp, os.path.getsize(tmp))
        jpg = wxgf_to_jpeg(tmp)
        if jpg:
            cap = describe_image(jpg)
            if cap:
                return cap

    if not p and not tmp:
        _log("no image file found for message")
    return None


# ---------------- 表情包（emoticon）----------------
# 微信 4.x 表情缓存文件：AES-128-CBC，key=IV；key = md5(f"{seed}{wxid}EMOTICON") hex 解码前 16 字节。
# seed 是账号级数字串（在 Weixin.exe 主进程内存里）；wxid 是数据目录名去掉 _xxxx 后缀。

_EMO_MAGICS = (b"\x89PNG", b"GIF8", b"\xff\xd8\xff", b"wxgf", b"RIFF")
_emo_key_cache = None


def _newest_emoticon_once(trigger_ts, exclude=None):
    cands = []
    for p in glob.glob(EMOTICON_GLOB):
        try:
            mt = os.path.getmtime(p)
        except OSError:
            continue
        if os.path.isfile(p) and mt >= trigger_ts - 15 and not (exclude and p in exclude):
            cands.append((mt, p))
    if cands:
        cands.sort(reverse=True)
        return cands[0][1]
    return None


def _emoticon_wxid():
    try:
        for sub in os.listdir(WECHAT_ROOT):
            if sub.startswith("wxid_"):
                return sub.rsplit("_", 1)[0] if "_" in sub else sub
    except OSError:
        pass
    return ""


def decrypt_emoticon(path, key):
    try:
        C = open(path, "rb").read()
    except OSError:
        return None
    if not C or len(C) % 16:
        return None
    dec = AES.new(key, AES.MODE_CBC, key).decrypt(C)
    pad = dec[-1]
    if 0 < pad <= 16 and all(b == pad for b in dec[-pad:]):
        body = dec[:-pad]
        if body[:4] in _EMO_MAGICS:
            return body
    return None


def _scan_emoticon_key():
    """扫 Weixin.exe 主进程内存的数字串 seed → md5 派生 → 拿最新表情文件首块验证。"""
    sample = _newest_emoticon_once(0)
    if not sample:
        return None
    try:
        c0 = open(sample, "rb").read(16)
    except OSError:
        return None
    wxid = _emoticon_wxid()
    seed_re = re.compile(rb"(?<![0-9])(\d{8,12})(?![0-9])")
    for pid in _weixin_pids():
        h = kernel32.OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION, False, pid)
        if not h:
            continue
        try:
            seeds = set()
            addr = 0
            mbi = MEMORY_BASIC_INFORMATION()
            while addr < 0x7FFFFFFFFFFF:
                r = kernel32.VirtualQueryEx(h, ctypes.c_void_p(addr), ctypes.byref(mbi), ctypes.sizeof(mbi))
                if not r:
                    break
                if (mbi.State == MEM_COMMIT and mbi.Protect != PAGE_NOACCESS
                        and (mbi.Protect & PAGE_GUARD) == 0
                        and mbi.Protect in (2, 4, 8, 16, 32, 64, 128)
                        and 0 < mbi.RegionSize < 200 * 1024 * 1024):
                    buf = ctypes.create_string_buffer(mbi.RegionSize)
                    got = ctypes.c_size_t(0)
                    if kernel32.ReadProcessMemory(h, ctypes.c_void_p(mbi.BaseAddress), buf, mbi.RegionSize, ctypes.byref(got)):
                        data = buf.raw[:got.value]
                        for m in seed_re.finditer(data):
                            v = int(m.group(0))
                            if 100_000_000 < v < 4_000_000_000:
                                seeds.add(v)
                nxt = addr + mbi.RegionSize
                if nxt <= addr:
                    break
                addr = nxt
            import hashlib
            for s in seeds:
                key = bytes.fromhex(hashlib.md5(f"{s}{wxid}EMOTICON".encode()).hexdigest())[:16]
                try:
                    dec = AES.new(key, AES.MODE_CBC, key).decrypt(c0)
                except Exception:
                    continue
                if dec[:4] in _EMO_MAGICS:
                    _log("emoticon key found, seed=", s, "wxid=", wxid)
                    return key
        finally:
            kernel32.CloseHandle(h)
    return None


def find_emoticon_key(force=False):
    global _emo_key_cache
    if _emo_key_cache and not force:
        return _emo_key_cache
    if not force:
        try:
            k = bytes.fromhex(open(EMOTICON_KEY_FILE).read().strip())
            if len(k) == 16:
                sample = _newest_emoticon_once(0)
                if sample and decrypt_emoticon(sample, k) is None:
                    k = None
                if k:
                    _emo_key_cache = k
                    return k
        except (OSError, ValueError):
            pass
    k = _scan_emoticon_key()
    if k:
        _emo_key_cache = k
        try:
            with open(EMOTICON_KEY_FILE, "w") as f:
                f.write(k.hex())
        except OSError:
            pass
    return k


def caption_newest_emoticon(trigger_ts: float, wait_s: float = 10.0):
    """收到表情包消息后：等新的表情缓存文件 → AES-CBC 解密 → 识图 → 描述（失败 None）。"""
    deadline = time.time() + wait_s
    p = None
    while time.time() < deadline:
        with _claim_lock:
            p = _newest_emoticon_once(trigger_ts, exclude=_claimed_files)
        if p:
            break
        time.sleep(0.4)
    if not p:
        _log("no emoticon file found")
        return None
    with _claim_lock:
        _claimed_files.add(p)
    key = find_emoticon_key()
    if not key:
        _log("no emoticon key")
        return None
    dec = decrypt_emoticon(p, key)
    if dec is None:
        key = find_emoticon_key(force=True)
        dec = decrypt_emoticon(p, key) if key else None
    if dec is None:
        _log("emoticon decrypt failed")
        return None
    fmt = _detect_fmt(dec)
    _log("emoticon:", os.path.basename(p), len(dec), fmt)
    if fmt == "wxgf":
        jpg = wxgf_bytes_to_jpeg(dec)
        if not jpg:
            return None
        return describe_image(jpg)
    try:
        os.makedirs(MEDIA_DIR, exist_ok=True)
    except OSError:
        pass
    out = os.path.join(MEDIA_DIR, "emo-%d.%s" % (int(time.time()), fmt or "dat"))
    try:
        with open(out, "wb") as f:
            f.write(dec)
    except OSError:
        return None
    return describe_image(out)
