# -*- coding: utf-8 -*-
"""wxrpa_moments.py — 微信 4.1.8（Windows PC）朋友圈 UI 自动化。

2026-12-17 实测通过：发图文动态 / 读列表 / 评论 / 点赞。
前提：微信 PC 端已登录，4.1.15.56 实测可用（4.1.8 也测过；这套靠 UI 结构 +
      坐标比例，微信大版本更新后可能需要重新对坐标）。

用法（用 wxrpa 的 venv python 跑，详见 docs/MOMENTS.md）：
  python wxrpa_moments.py list                        # 读朋友圈列表（作者/文字/图片数/时间）
  python wxrpa_moments.py post "文案" --image 图.png  # 发图文动态（公开）
  python wxrpa_moments.py like 0                      # 给第 0 条点赞（0 = 列表最上面那条）
  python wxrpa_moments.py comment 0 "评论内容"        # 评论第 0 条
  python wxrpa_moments.py reply 245,1098 "回复内容"   # 回复别人的评论：先 shot 截图看那条评论的位图坐标传进来
  python wxrpa_moments.py shot 输出.png               # 抓朋友圈窗口位图（PrintWindow，不怕遮挡）

要点（踩过的坑）：
  - 「朋友圈」是独立的 Qt 窗口（标题 朋友圈 / class Qt51514QWindowIcon），
    UIA 能读到 sns_list 的 ListItem 名（作者+文字+包含N张图片+时间）。
  - 主窗口左侧的「朋友圈」按钮用 click_input 点（invoke 无效）。
  - 「发表」→ 弹 Windows「选择文件」#32770 对话框（文件名 Edit auto_id=1148，
    打开按钮 auto_id=1）→ 选图后出现 SnsPublishPanel（文案 Edit + 发表按钮）。
    panel 的「发表」按钮 invoke 无效，必须 click_input。
  - 动态右下角的「··」是自绘按钮，UIA 里没有：按动态 ListItem 的 rect 右下角算坐标
    （已验证：right-56, bottom-22）。
    弹出菜单是 ~272x54 的 Qt 小窗（class 含 ToolSaveBits，标题 Weixin），
    左半边是「赞」，右半边是「评论」。
  - 评论框自绘：点评论区矩形中间聚焦 → 剪贴板 + Ctrl+V → 点右下角绿色「发送」
    （roughly: right-118, bottom-45，评论区 = ListItem '评论区' 的 rect）。
  - 朋友圈窗口最小化 = 微信会直接把它关掉（重开即可，动态不丢）。
  - 所有鼠标点击都要求窗口在前台；这个脚本用 AttachThreadInput 强制置前，
    操作会短暂抢焦点。
  - 坐标统一用物理像素：进程开头 SetProcessDpiAwareness(2)。
  - 屏幕缩放如果变了，坐标照 UIA rect 走（UIA 给的是物理像素），没问题。
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
import time

try:
    import ctypes

    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

import pyautogui
import win32api
import win32clipboard
import win32con
import win32gui
import win32process
from pywinauto import Desktop

PAUSE = 0.35


def _enum_visible():
    out = []

    def cb(h, _):
        try:
            if win32gui.IsWindowVisible(h):
                out.append((h, win32gui.GetClassName(h), win32gui.GetWindowText(h)))
        except Exception:
            pass

    win32gui.EnumWindows(cb, None)
    return out


def find_moments_window():
    for h, cls, title in _enum_visible():
        if title == "朋友圈" and cls.startswith("Qt"):
            return h
    return None


def find_main_window():
    for h, cls, title in _enum_visible():
        if title == "微信" and cls.startswith("Qt"):
            return h
    return None


def find_file_dialog(weixin_pids):
    for h, cls, title in _enum_visible():
        if cls == "#32770" and title == "选择文件":
            try:
                _, pid = win32process.GetWindowThreadProcessId(h)
            except Exception:
                pid = 0
            if pid in weixin_pids:
                return h
    return None


def force_foreground(h):
    """把窗口强拉到前台（AttachThreadInput 绕过前台锁）。"""
    if win32gui.GetForegroundWindow() == h:
        return True
    cur = win32api.GetCurrentThreadId()
    fg = win32gui.GetForegroundWindow()
    ft = win32process.GetWindowThreadProcessId(fg)[0]
    tt = win32process.GetWindowThreadProcessId(h)[0]
    try:
        win32process.AttachThreadInput(cur, ft, True)
        win32process.AttachThreadInput(cur, tt, True)
        win32gui.ShowWindow(h, win32con.SW_RESTORE)
        win32gui.BringWindowToTop(h)
        win32gui.SetForegroundWindow(h)
    finally:
        win32process.AttachThreadInput(cur, ft, False)
        win32process.AttachThreadInput(cur, tt, False)
    time.sleep(0.2)
    return win32gui.GetForegroundWindow() == h


def _uia(h):
    # 返回 WindowSpecification（有 child_window / descendants）
    return Desktop(backend="uia").window(handle=h)


def _rect(e):
    r = e.rectangle()
    return r.left, r.top, r.right, r.bottom


def open_moments():
    h = find_moments_window()
    if h:
        return h
    main = find_main_window()
    if not main:
        raise RuntimeError("找不到微信主窗口（微信没开？）")
    force_foreground(main)
    btn = _uia(main).child_window(title="朋友圈", control_type="Button").wrapper_object()
    btn.click_input()
    deadline = time.time() + 10
    while time.time() < deadline:
        time.sleep(0.5)
        h = find_moments_window()
        if h:
            return h
    raise RuntimeError("朋友圈窗口没打开")


def get_feed(h=None):
    """返回动态列表 [(elem, rect, name)]，按屏幕上从上到下。"""
    h = h or open_moments()
    w = _uia(h)
    sns = w.child_window(auto_id="sns_list", control_type="List").wrapper_object()
    items = []
    for e in sns.children():
        try:
            info = e.element_info
            if info.control_type != "ListItem":
                continue
            name = (info.name or "").strip()
            if not name or name in ("评论区",) or name.startswith("余下"):
                continue
            items.append((e, _rect(e), name))
        except Exception:
            pass
    return h, items


def _dump_name(name):
    # "Lucien 文案… 包含1张图片 5分钟前" → 去换行
    return name.replace("\n", " ").strip()


def _wait_menu(timeout=2.0):
    """等「··」弹出的菜单小窗出现（Qt…ToolSaveBits / 标题 Weixin）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        for h, cls, title in _enum_visible():
            if "ToolSaveBits" in cls:
                return h
        time.sleep(0.05)
    return None


def _open_dots_menu(h, item_rect):
    """点动态的「··」，返回弹出菜单 hwnd。"""
    l, t, r, b = item_rect
    x, y = r - 56, b - 22
    force_foreground(h)
    time.sleep(0.15)
    pyautogui.click(x, y)
    menu = _wait_menu(2.0)
    if not menu:
        # 偶尔第一下只是激活窗口；重试一次
        force_foreground(h)
        time.sleep(0.15)
        pyautogui.click(x, y)
        menu = _wait_menu(2.0)
    if not menu:
        raise RuntimeError("没点到「··」菜单")
    return menu


def _click_menu_item(menu, which):
    """which: 'like' | 'comment'。菜单约 272x54，左半赞右半评论。"""
    l, t, r, b = win32gui.GetWindowRect(menu)
    mid = (t + b) // 2
    if which == "like":
        x = l + int((r - l) * 0.21)
    else:
        x = l + int((r - l) * 0.80)
    pyautogui.click(x, mid)
    time.sleep(0.8)


def _set_clipboard(text):
    win32clipboard.OpenClipboard()
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardText(text, win32clipboard.CF_UNICODETEXT)
    finally:
        win32clipboard.CloseClipboard()


def _find_comment_listitem(h):
    w = _uia(h)
    for e in w.descendants():
        try:
            info = e.element_info
            if info.control_type == "ListItem" and (info.name or "").strip() == "评论区":
                return e
        except Exception:
            pass
    return None


# ----------------------------- 命令实现 -----------------------------


def cmd_list(args):
    h = find_moments_window()
    if not h:
        print("朋友圈窗口没开，正在打开…")
        h = open_moments()
        time.sleep(2.0)
    h, items = get_feed(h)
    print(f"朋友圈窗口 {hex(h)}，动态 {len(items)} 条：")
    for i, (e, rect, name) in enumerate(items):
        print(f"[{i}] {_dump_name(name)}   rect={rect}")


def cmd_post(args):
    image = args.image
    text = args.text or ""
    if not image:
        raise SystemExit("发图文动态必须带 --image")
    image = os.path.abspath(image).replace("/", "\\")
    h = open_moments()
    w = _uia(h)
    # 1) 顶部相机「发表」
    force_foreground(h)
    time.sleep(0.2)
    btn = w.child_window(title="发表", control_type="Button").wrapper_object()
    btn.click_input()
    # 2) 等「选择文件」对话框
    deadline = time.time() + 8
    dlg_h = None
    pids = set()
    try:
        _, pid = win32process.GetWindowThreadProcessId(h)
        pids.add(pid)
    except Exception:
        pass
    while time.time() < deadline:
        dlg_h = find_file_dialog(pids)
        if dlg_h:
            break
        time.sleep(0.3)
    if not dlg_h:
        raise RuntimeError("「选择文件」对话框没出现")
    dlg = Desktop(backend="uia").window(handle=dlg_h)
    ed = dlg.child_window(auto_id="1148", control_type="Edit").wrapper_object()
    ed.set_edit_text(image)
    time.sleep(0.2)
    dlg.child_window(auto_id="1", control_type="Button").wrapper_object().invoke()
    # 3) 等 SnsPublishPanel
    deadline = time.time() + 8
    panel = None
    while time.time() < deadline:
        time.sleep(0.4)
        try:
            spec = w.child_window(auto_id="SnsPublishPanel")
            if spec.exists():
                panel = spec
                break
        except Exception:
            panel = None
    if not panel:
        raise RuntimeError("发表编辑面板没出现")
    if text:
        panel.child_window(control_type="Edit").wrapper_object().set_edit_text(text)
        time.sleep(0.4)
    # 4) 点「发表」（invoke 无效）
    force_foreground(h)
    time.sleep(0.2)
    pub = panel.child_window(title="发表", control_type="Button").wrapper_object()
    pub.click_input()
    time.sleep(1.5)
    try:
        still = w.child_window(auto_id="SnsPublishPanel").exists()
    except Exception:
        still = False
    if still:
        raise RuntimeError("点了发表但面板还在，可能没发出去")
    time.sleep(1.5)
    print("发布完成。")


def _pick_item(h, index):
    h, items = get_feed(h)
    if not items:
        raise RuntimeError("朋友圈没有动态")
    if index < 0 or index >= len(items):
        raise RuntimeError(f"index 越界（共 {len(items)} 条）")
    e, rect, name = items[index]
    print("目标动态：", _dump_name(name)[:60])
    return h, rect


def cmd_like(args):
    h, rect = _pick_item(open_moments(), args.index)
    menu = _open_dots_menu(h, rect)
    _click_menu_item(menu, "like")
    time.sleep(0.8)
    print("已点赞。")


def cmd_comment(args):
    h, rect = _pick_item(open_moments(), args.index)
    menu = _open_dots_menu(h, rect)
    _click_menu_item(menu, "comment")
    time.sleep(0.5)
    li = _find_comment_listitem(h)
    if li is None:
        raise RuntimeError("评论区没展开")
    l, t, r, b = _rect(li)
    force_foreground(h)
    time.sleep(0.15)
    pyautogui.click((l + r) // 2, (t + b) // 2)
    time.sleep(0.4)
    _set_clipboard(args.text)
    pyautogui.hotkey("ctrl", "v")
    time.sleep(0.6)
    # 发送按钮：评论区右下角
    pyautogui.click(r - 118, b - 45)
    time.sleep(1.2)
    # 验证：UIA 里应在评论区附近读到这条文字
    w = _uia(h)
    found = False
    for e in w.descendants():
        try:
            if args.text[:12] in (e.element_info.name or ""):
                found = True
                break
        except Exception:
            pass
    print("评论发送完成。" + ("（已在列表里看到）" if found else "（UIA 没读到文字，建议截图确认）"))


def cmd_reply(args):
    """回复别人的评论：点评论文字（位图坐标 x,y）→ 回复框 → 粘贴 → 发送。
    位图坐标 = 朋友圈窗口 shot 图（862x1291）里的像素坐标。
    注意：回复框有自动收起超时，点击后要一气呵成。"""
    h = open_moments()
    rx, ry = args.at.split(",")
    rx, ry = int(rx), int(ry)
    l, t, r, b = win32gui.GetWindowRect(h)
    w, hh = r - l, b - t
    sx = l + int(rx / 862 * w)
    sy = t + int(ry / 1291 * hh)
    force_foreground(h)
    time.sleep(0.15)
    pyautogui.click(sx, sy)
    time.sleep(0.9)
    _set_clipboard(args.text)
    pyautogui.hotkey("ctrl", "v")
    time.sleep(0.6)
    # 发送按钮：回复框右下（实测两次都在位图 (737,1202)）
    px = l + int(737 / 862 * w)
    py = t + int(1202 / 1291 * hh)
    pyautogui.click(px, py)
    time.sleep(1.3)
    print("回复已发送（建议 shot 截图确认）。")


def cmd_shot(args):
    sys.path.insert(0, __file__.rsplit("\\", 1)[0])
    from pwshot import shot

    h = open_moments()
    out = args.path or os.path.join(tempfile.gettempdir(), "moments_shot.png")
    ok, got, size = shot(h, out)
    print(f"已存 {out} size={size} ok={ok}")


def main():
    p = argparse.ArgumentParser(description="微信朋友圈 UI 自动化")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list")
    pp = sub.add_parser("post")
    pp.add_argument("text")
    pp.add_argument("--image", required=True)
    pl = sub.add_parser("like")
    pl.add_argument("index", type=int, nargs="?", default=0)
    pc = sub.add_parser("comment")
    pc.add_argument("index", type=int)
    pc.add_argument("text")
    pr = sub.add_parser("reply")
    pr.add_argument("at", help="评论文字的位图坐标 x,y（用 shot 图量）")
    pr.add_argument("text")
    ps = sub.add_parser("shot")
    ps.add_argument("path", nargs="?")

    args = p.parse_args()
    {"list": cmd_list, "post": cmd_post, "like": cmd_like, "comment": cmd_comment, "reply": cmd_reply, "shot": cmd_shot}[args.cmd](args)


if __name__ == "__main__":
    main()
