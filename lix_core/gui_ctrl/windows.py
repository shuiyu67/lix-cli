"""窗口管理层：枚举、查找、激活、移动、缩放、关闭。走 win32gui / win32api。"""
from __future__ import annotations

from typing import List, Optional, Tuple

import win32api
import win32con
import win32gui


def list_windows(include_invisible: bool = False) -> List[Tuple[int, str, str]]:
    """枚举顶层窗口，返回 [(hwnd, 标题, 类名), ...]。"""
    out = []

    def _enum(hwnd, _):
        if not win32gui.IsWindow(hwnd):
            return True
        if not include_invisible and not win32gui.IsWindowVisible(hwnd):
            return True
        title = win32gui.GetWindowText(hwnd)
        if title:
            out.append((hwnd, title, win32gui.GetClassName(hwnd)))
        return True

    win32gui.EnumWindows(_enum, None)
    return out


def find_window(title: str, exact: bool = False) -> Optional[int]:
    """按标题查找窗口句柄。exact=True 精确匹配，否则子串匹配。"""
    for hwnd, t, _ in list_windows():
        if (t == title) if exact else (title in t):
            return hwnd
    return None


def find_windows(title: str) -> List[int]:
    """按标题子串找所有匹配窗口。"""
    return [h for h, t, _ in list_windows() if title in t]


def active_window() -> Optional[int]:
    """当前前台窗口句柄。"""
    try:
        return win32gui.GetForegroundWindow()
    except Exception:
        return None


def window_info(hwnd: int) -> dict:
    """窗口的位置、尺寸、标题、类名、可见性。"""
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    return {
        "hwnd": hwnd,
        "title": win32gui.GetWindowText(hwnd),
        "class": win32gui.GetClassName(hwnd),
        "left": left, "top": top,
        "right": right, "bottom": bottom,
        "width": right - left, "height": bottom - top,
        "visible": win32gui.IsWindowVisible(hwnd),
    }


def set_foreground(hwnd: int) -> bool:
    """把窗口置前台。跨线程时用 AttachThreadInput 保证 SetForegroundWindow 成功。"""
    try:
        fg = win32gui.GetForegroundWindow()
        fg_tid = win32api.GetCurrentThreadId()
        tgt_tid = win32api.GetWindowThreadProcessId(hwnd, 0)
        attached = False
        if tgt_tid != fg_tid:
            win32api.AttachThreadInput(fg_tid, tgt_tid, True)
            attached = True
        win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
        win32gui.SetForegroundWindow(hwnd)
        if attached:
            win32api.AttachThreadInput(fg_tid, tgt_tid, False)
        return True
    except Exception:
        return False


def activate(hwnd: int) -> bool:
    """还原并激活窗口。"""
    try:
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        return set_foreground(hwnd)
    except Exception:
        return False


def move_resize(hwnd: int, x: int, y: int, w: int, h: int) -> bool:
    """移动并调整窗口大小。"""
    try:
        win32gui.MoveWindow(hwnd, x, y, w, h, True)
        return True
    except Exception:
        return False


def show_state(hwnd: int, state: str) -> bool:
    """minimize / maximize / restore。"""
    sw = {"minimize": win32con.SW_MINIMIZE,
          "maximize": win32con.SW_MAXIMIZE,
          "restore": win32con.SW_RESTORE}.get(state)
    if sw is None:
        return False
    try:
        win32gui.ShowWindow(hwnd, sw)
        return True
    except Exception:
        return False


def close_window(hwnd: int) -> bool:
    """发 WM_CLOSE 让窗口自行关闭，不强杀进程。"""
    try:
        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        return True
    except Exception:
        return False


def window_pid(hwnd: int) -> Optional[int]:
    """窗口所属进程 ID。"""
    try:
        return win32api.GetWindowThreadProcessId(hwnd, 0)[0]
    except Exception:
        return None
