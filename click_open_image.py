# -*- coding: utf-8 -*-
"""click_open_image.py — 把 Lucia 窗口临时挪回屏幕内，鼠标点一下图片气泡看大图
（让微信把 AES key 载入内存），点完立刻把窗口挪回屏幕外，扫 key → 解密 → 识图。"""
import os
import sys
import time
import win32gui
import win32con
from pywinauto import Desktop

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def top_windows():
    out = set()
    win32gui.EnumWindows(lambda h, _: out.add(h) if win32gui.IsWindowVisible(h) else None, None)
    return out


def main():
    hits = []
    win32gui.EnumWindows(lambda h, _: hits.append(h) if win32gui.IsWindowVisible(h) and win32gui.GetWindowText(h) == "Lucia" else None, None)
    if not hits:
        log("no Lucia window")
        return
    h = hits[0]
    r0 = win32gui.GetWindowRect(h)
    log("Lucia handle", h, "rect", r0)

    # 1) 挪回屏幕内
    win32gui.SetWindowPos(h, 0, 120, 120, 760, 820, win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE)
    time.sleep(0.8)

    w = Desktop(backend="uia").window(handle=h)
    cl = w.child_window(title="消息", control_type="List")
    item = None
    for it in cl.children():
        try:
            if it.class_name() == "mmui::ChatBubbleReferItemView":
                item = it
                break
        except Exception:
            pass
    if item is None:
        log("no image bubble in list")
        win32gui.SetWindowPos(h, 0, r0[0], r0[1], r0[2] - r0[0], r0[3] - r0[1], win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE)
        return

    before = top_windows()
    try:
        item.click_input()
        log("clicked image bubble")
    except Exception as e:
        log("click err:", repr(e)[:200])
    time.sleep(2.5)
    after = top_windows()
    new = after - before
    log("new windows:", [(x, win32gui.GetClassName(x), repr(win32gui.GetWindowText(x))[:40]) for x in new])
    for x in new:
        try:
            win32gui.SetWindowPos(x, 0, -4000, 100, 760, 820, win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE)
        except Exception:
            pass

    # 2) 把 Lucia 窗口挪回屏幕外
    win32gui.SetWindowPos(h, 0, r0[0], r0[1], r0[2] - r0[0], r0[3] - r0[1], win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE)
    log("Lucia parked back")

    # 3) 扫 key
    import wxrpa_media as m
    t0 = time.time()
    k = m.find_aes_key(force=True)
    log("key:", k, "in %.1fs" % (time.time() - t0))
    if not k:
        return
    p = m.newest_image_for_trigger(time.time() - 1200)
    log("dat:", p)
    if not p:
        return
    dec, fmt = m.decrypt_dat(p, k)
    log("decrypt:", fmt, len(dec) if dec else 0)
    if dec is None:
        return
    import os
    os.makedirs(m.MEDIA_DIR, exist_ok=True)
    out = os.path.join(m.MEDIA_DIR, "img-%d.%s" % (int(time.time()), fmt))
    open(out, "wb").write(dec)
    log("saved", out)
    cap = m.describe_image(out)
    log("caption:", repr(cap)[:500] if cap else None)
    if cap:
        import tempfile
        open(os.path.join(tempfile.gettempdir(), "wxrpa_caption_out.txt"), "w", encoding="utf-8").write(cap)
    log("all done")


if __name__ == "__main__":
    main()
