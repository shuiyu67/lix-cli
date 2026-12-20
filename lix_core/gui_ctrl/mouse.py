"""鼠标操作层：移动、点击、拖拽、滚动。走 user32 原生 API，零外部依赖。"""
from __future__ import annotations

import ctypes
import time
from typing import Optional, Tuple

_user32 = None


def _u():
    global _user32
    if _user32 is None:
        _user32 = ctypes.windll.user32
    return _user32


# mouse_event 标志位
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800

_BTN_DOWN = {
    "left": MOUSEEVENTF_LEFTDOWN,
    "right": MOUSEEVENTF_RIGHTDOWN,
    "middle": MOUSEEVENTF_MIDDLEDOWN,
}
_BTN_UP = {
    "left": MOUSEEVENTF_LEFTUP,
    "right": MOUSEEVENTF_RIGHTUP,
    "middle": MOUSEEVENTF_MIDDLEUP,
}


def position() -> Tuple[int, int]:
    """当前光标位置。"""
    pt = ctypes.wintypes.POINT()
    _u().GetCursorPos(ctypes.byref(pt))
    return (pt.x, pt.y)


def move(x: int, y: int, duration: float = 0.0, steps: int = 0) -> Tuple[int, int]:
    """移动光标。duration > 0 时按 steps 分步平滑移动。"""
    if duration > 0 and steps > 1:
        sx, sy = position()
        for i in range(1, steps + 1):
            t = i / steps
            _u().SetCursorPos(int(sx + (x - sx) * t), int(sy + (y - sy) * t))
            time.sleep(duration / steps)
    else:
        _u().SetCursorPos(int(x), int(y))
    return position()


def click(x: int, y: int, button: str = "left", clicks: int = 1,
          delay: float = 0.03) -> Tuple[int, int]:
    """移动到 (x, y) 并点击。clicks=2 为双击。"""
    move(x, y)
    time.sleep(0.02)
    down = _BTN_DOWN.get(button, MOUSEEVENTF_LEFTDOWN)
    up = _BTN_UP.get(button, MOUSEEVENTF_LEFTUP)
    for _ in range(max(1, clicks)):
        _u().mouse_event(down, 0, 0, 0, 0)
        time.sleep(delay)
        _u().mouse_event(up, 0, 0, 0, 0)
        time.sleep(delay)
    return position()


def right_click(x: int, y: int) -> Tuple[int, int]:
    return click(x, y, button="right")


def double_click(x: int, y: int) -> Tuple[int, int]:
    return click(x, y, clicks=2)


def drag(x1: int, y1: int, x2: int, y2: int, button: str = "left",
         duration: float = 0.4, steps: int = 16) -> Tuple[int, int]:
    """从 (x1, y1) 拖到 (x2, y2)，按下左键移动再释放。"""
    move(x1, y1)
    time.sleep(0.03)
    down = _BTN_DOWN.get(button, MOUSEEVENTF_LEFTDOWN)
    up = _BTN_UP.get(button, MOUSEEVENTF_LEFTUP)
    _u().mouse_event(down, 0, 0, 0, 0)
    time.sleep(0.05)
    for i in range(1, max(2, steps) + 1):
        t = i / max(2, steps)
        _u().SetCursorPos(int(x1 + (x2 - x1) * t), int(y1 + (y2 - y1) * t))
        time.sleep(duration / max(2, steps))
    _u().mouse_event(up, 0, 0, 0, 0)
    return position()


def scroll(amount: int, x: Optional[int] = None, y: Optional[int] = None) -> Tuple[int, int]:
    """滚动滚轮。amount 正数向下、负数向上，单位「格」。"""
    if x is not None and y is not None:
        move(x, y)
    _u().mouse_event(MOUSEEVENTF_WHEEL, 0, 0, int(amount * 120), 0)
    return position()


def wait(seconds: float) -> None:
    """暂停，给目标应用反应时间。"""
    time.sleep(seconds)
