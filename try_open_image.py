# -*- coding: utf-8 -*-
"""try_open_image.py — 等一条新的图片气泡出现，用 UIA Invoke 点开看大图（让 AES key 进内存）。
打开后把新窗口挪到屏幕外，等 200 秒（等桥那边扫完 key 解密），然后 WM_CLOSE 关掉。"""
import sys
import time
import win32gui
import win32con
from pywinauto import Desktop

sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def top_windows():
    out = []
    win32gui.EnumWindows(lambda h, _: out.append(h) if win32gui.IsWindowVisible(h) else None, None)
    return set(out)


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def main():
    hits = []
    win32gui.EnumWindows(lambda h, _: hits.append(h) if win32gui.IsWindowVisible(h) and win32gui.GetWindowText(h) == "Lucia" else None, None)
    if not hits:
        log("no Lucia window")
        return
    w = Desktop(backend="uia").window(handle=hits[0])
    deadline = time.time() + 600
    clicked = False
    while time.time() < deadline and not clicked:
        try:
            cl = w.child_window(title="消息", control_type="List")
            for it in cl.children():
                try:
                    cls = it.class_name()
                    txt = it.window_text()
                except Exception:
                    continue
                if cls == "mmui::ChatBubbleReferItemView" and txt in ("图片", "[图片]"):
                    log("image bubble found:", cls, repr(txt), "-> invoke")
                    before = top_windows()
                    try:
                        it.invoke()
                        log("invoke ok")
                    except Exception as e:
                        log("invoke err:", repr(e)[:150])
                        try:
                            it.iface_legacy_iaccessible.DoDefaultAction()
                            log("legacy default action ok")
                        except Exception as e2:
                            log("legacy err:", repr(e2)[:150])
                    time.sleep(1.5)
                    after = top_windows()
                    new = after - before
                    log("new windows:", [(h, win32gui.GetWindowText(h)) for h in new])
                    for h in new:
                        try:
                            win32gui.SetWindowPos(h, 0, -4000, 100, 760, 820, win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE)
                        except Exception:
                            pass
                    clicked = True
                    break
        except Exception as e:
            log("poll err:", repr(e)[:150])
        time.sleep(0.8)
    if not clicked:
        log("timeout, no image bubble seen")
        return
    log("hold viewer open 200s ...")
    time.sleep(200)
    for h in new:
        try:
            if win32gui.IsWindow(h):
                win32gui.PostMessage(h, win32con.WM_CLOSE, 0, 0)
                log("closed", h)
        except Exception as e:
            log("close err", repr(e)[:100])
    log("done")


if __name__ == "__main__":
    main()
