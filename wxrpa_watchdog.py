#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""wxrpa_watchdog.py — 盯 wxrpa_bridge 的心跳，卡死/挂了就自动重启。

- 心跳：bridge 的 worker 每轮写 heartbeat.txt（epoch 秒）；UIA 调用一旦卡死，心跳停。
- 判定：进程没了 / 心跳超过 STALE_SECONDS 没更新 / 端口不通 → 重启。
- bridge 重启后会靠 last_text.txt 补回断档消息。
"""
import ctypes
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
HEARTBEAT = os.path.join(BASE, "heartbeat.txt")
PIDFILE = os.path.join(BASE, "bridge.pid")
BRIDGE = os.path.join(BASE, "wxrpa_bridge.py")
HOME = os.path.expanduser("~")
LOG = os.path.join(HOME, ".wxrpa-bridge.log")
WLOG = os.path.join(HOME, ".wxrpa-watchdog.log")
PORT = 49330
STALE_SECONDS = 75
GRACE_SECONDS = 60
MIN_RESTART_GAP = 30
CHECK_INTERVAL = 10
CREATE_NEW_PROCESS_GROUP = 0x00000200
DETACHED_PROCESS = 0x00000008
PROBE_INTERVAL = 60
PROBE_TIMEOUT = 25
PROBE_FAILS_TO_RESTART = 2

PROBE_CODE = (
    "import sys, win32gui\n"
    "from pywinauto import Desktop\n"
    "hits=[]\n"
    "win32gui.EnumWindows(lambda h,_: hits.append(h) if win32gui.IsWindowVisible(h) and win32gui.GetWindowText(h)=='Lucia' else None, None)\n"
    "if hits:\n"
    "    w=Desktop(backend='uia').window(handle=hits[0])\n"
    "    cl=w.child_window(title='消息', control_type='List')\n"
    "    texts=[it.window_text() for it in cl.children() if it.class_name()=='mmui::ChatTextItemView']\n"
    "    sys.stdout.buffer.write((texts[-1] if texts else '').encode('utf-8'))\n"
)


def probe_last_text():
    """独立新进程看一眼聊天窗口最后一条文本；失败返回 None。"""
    try:
        r = subprocess.run([sys.executable, "-c", PROBE_CODE], capture_output=True, timeout=PROBE_TIMEOUT)
        if r.returncode != 0:
            return None
        return r.stdout.decode("utf-8", "replace").strip()
    except Exception:
        return None


def bridge_view():
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/" % PORT, timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data.get("last_text")
    except Exception:
        return None


def log(msg):
    try:
        with open(WLOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except Exception:
        pass


def read_pid():
    try:
        return int(open(PIDFILE).read().strip())
    except Exception:
        return None


def pid_alive(pid):
    if not pid:
        return False
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return False
    code = ctypes.c_ulong()
    ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
    ctypes.windll.kernel32.CloseHandle(h)
    return bool(ok) and code.value == 259  # STILL_ACTIVE


def read_hb():
    try:
        v = float(open(HEARTBEAT).read().strip())
        return v if v > 0 else None
    except Exception:
        return None


def port_ok():
    try:
        s = socket.create_connection(("127.0.0.1", PORT), timeout=2)
        s.close()
        return True
    except Exception:
        return False


def kill_pid(pid):
    if not pid:
        return
    subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)


def start_bridge():
    out = open(LOG, "a", encoding="utf-8", errors="replace")
    try:
        os.remove(HEARTBEAT)
    except Exception:
        pass
    p = subprocess.Popen(
        [sys.executable, "-u", BRIDGE],
        cwd=BASE,
        stdout=out,
        stderr=subprocess.STDOUT,
        creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
        close_fds=True,
    )
    log("started bridge pid=%d" % p.pid)
    return p.pid


def main():
    log("watchdog started, pid=%d" % os.getpid())
    last_restart = 0.0
    last_hb = 0.0
    last_probe = 0.0
    blind = 0
    while True:
        try:
            now = time.time()
            pid = read_pid()
            alive = pid_alive(pid)
            if not alive:
                kill_pid(pid)
                if now - last_restart >= MIN_RESTART_GAP:
                    log("bridge dead (pid=%s), restarting" % pid)
                    start_bridge()
                    last_restart = now
                    last_hb = 0.0
                    blind = 0
            elif now - last_restart > GRACE_SECONDS:
                hb = read_hb()
                if hb:
                    last_hb = hb
                age = now - (last_hb or last_restart)
                if age > STALE_SECONDS:
                    log("heartbeat stale (age=%.0fs, pid=%s), restarting" % (age, pid))
                    kill_pid(pid)
                    time.sleep(1.5)
                    start_bridge()
                    last_restart = now
                    last_hb = 0.0
                    blind = 0
                elif not port_ok():
                    log("port %d not listening (pid=%s alive), restarting" % (PORT, pid))
                    kill_pid(pid)
                    time.sleep(1.5)
                    start_bridge()
                    last_restart = now
                    last_hb = 0.0
                    blind = 0
                elif now - last_probe >= PROBE_INTERVAL:
                    last_probe = now
                    p = probe_last_text()
                    b = bridge_view()
                    if p and b is not None and p != b:
                        blind += 1
                        log("probe mismatch #%d: probe=%r bridge=%r" % (blind, p[:40], b[:40]))
                        if blind >= PROBE_FAILS_TO_RESTART:
                            log("bridge alive but blind, restarting")
                            kill_pid(pid)
                            time.sleep(1.5)
                            start_bridge()
                            last_restart = now
                            last_hb = 0.0
                            blind = 0
                    else:
                        blind = 0
        except Exception as e:
            log("watchdog err: %r" % (e,))
        time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    main()
