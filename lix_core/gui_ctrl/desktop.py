"""组合层：把感知、操作、系统三层串成 agent 可直接调用的动作。

设计原则：UIA → IAccessible → 窗口树 三级降级；任何一步失败都返回结构化结果，
不抛致命异常，让 agent 能自行判断下一步。
"""
from __future__ import annotations

from typing import Optional

from . import clipboard, ia, keyboard, mouse, screen, uia, windows


def gui_status() -> dict:
    """环境与能力状态，供 agent 先判断可用性。"""
    uia_ok = uia.available()
    ia_ok = ia.available()
    return {
        "platform": "windows",
        "screen": list(screen.screen_size()),
        "monitors": screen.monitor_count(),
        "uia_available": uia_ok,
        "uia_note": ("UIA 可用，走元素树" if uia_ok
                     else "UIA 不可用，元素操作降级为窗口树"),
        "ia_available": ia_ok,
        "ia_note": ("IAccessible 可用，走控件树" if ia_ok
                    else "IAccessible 不可用"),
    }


def snapshot(region=None) -> dict:
    """截屏 + 窗口清单，返回结构化状态。shot 为 PIL Image。"""
    img = screen.capture_region(*region) if region else screen.capture_full()
    return {
        "screen": list(screen.screen_size()),
        "windows": [{"hwnd": h, "title": t, "class": c}
                    for h, t, c in windows.list_windows()],
        "uia": uia.available(),
        "shot": img,
    }


def look(region=None):
    """截屏，返回 PIL Image。"""
    if region:
        return screen.capture_region(*region)
    return screen.capture_full()


def click_at(x, y, button="left", clicks=1):
    mouse.click(x, y, button=button, clicks=clicks)
    return mouse.position()


def click_image(template: str, threshold: float = 0.90, region=None):
    """找图并点击，返回中心坐标；找不到返回 None。"""
    pt = screen.find_image(template, threshold, region)
    if pt is None:
        return None
    mouse.click(*pt)
    return pt


def click_text(text: str, window: Optional[int] = None,
               exact: bool = False) -> Optional[tuple]:
    """找文本并点击。三级降级：UIA → IAccessible → 窗口树。返回点击坐标或 None。

    UIA 命中：点击控件中心（最准，本机不可用）。
    IAccessible 命中：若控件提供边界则点中心，否则用窗口标题栏中心。
    窗口树兜底：点窗口标题栏中心。
    """
    # 第 1 级：UIA
    if uia.available():
        try:
            el = uia.find_element(hwnd=window, name=text)
            if el is not None:
                c = uia.element_center(el)
                if c:
                    mouse.click(*c)
                    return c
        except uia.UIAUnavailable:
            pass

    # 第 2 级：IAccessible
    if ia.available():
        try:
            hwnd = window if window else windows.find_window(text, exact=exact)
            if hwnd:
                el = ia.find_element(hwnd=hwnd, name=text)
                if el is not None:
                    c = ia.element_center(el)
                    if c:
                        mouse.click(*c)
                        ia.release(el)
                        return c
                    # IAccessible 命中但无边界：降级用窗口标题栏中心
                    ia.release(el)
                    info = windows.window_info(hwnd)
                    c = ((info["left"] + info["right"]) // 2,
                         (info["top"] + info["bottom"]) // 2)
                    mouse.click(*c)
                    return c
        except ia.IAUnavailable:
            pass

    # 第 3 级：窗口树兜底
    hwnd = window if window else windows.find_window(text, exact=exact)
    if hwnd is None:
        return None
    info = windows.window_info(hwnd)
    c = ((info["left"] + info["right"]) // 2,
         (info["top"] + info["bottom"]) // 2)
    mouse.click(*c)
    return c


def find_control(text: str, window: Optional[int] = None,
                 exact: bool = False) -> Optional[dict]:
    """在控件树中查找控件，返回结构化信息。UIA → IAccessible → 窗口树。

    返回：{"name":..., "role":..., "hwnd":..., "source":..., "bounds":...}
    找不到返回 None。
    """
    hwnd = window if window else windows.find_window(text, exact=exact)

    # 第 1 级：UIA
    if uia.available():
        try:
            el = uia.find_element(hwnd=hwnd, name=text)
            if el is not None:
                b = uia.element_bounds(el)
                info = {"name": text, "role": None, "hwnd": hwnd,
                        "source": "uia", "bounds": b}
                return info
        except uia.UIAUnavailable:
            pass

    # 第 2 级：IAccessible
    if ia.available() and hwnd:
        try:
            el = ia.find_element(hwnd=hwnd, name=text)
            if el is not None:
                role = ia.element_role(el)
                b = ia.element_bounds(el)
                ia.release(el)
                return {"name": text, "role": role, "hwnd": hwnd,
                        "source": "ia", "bounds": b}
        except ia.IAUnavailable:
            pass

    # 第 3 级：窗口树
    if hwnd is not None:
        info = windows.window_info(hwnd)
        return {"name": text, "role": None, "hwnd": hwnd,
                "source": "window_tree",
                "bounds": (info["left"], info["top"],
                           info["width"], info["height"])}
    return None


def type_text(text: str, delay: float = 0.02) -> int:
    return keyboard.type_text(text, delay)


def press(key: str) -> None:
    keyboard.press(key)


def hotkey(keys: str) -> None:
    keyboard.hotkey(keys)


def move(x, y):
    return mouse.move(x, y)


def drag(x1, y1, x2, y2):
    return mouse.drag(x1, y1, x2, y2)


def scroll(amount: int, x=None, y=None):
    return mouse.scroll(amount, x, y)


def activate(title: str, exact: bool = False):
    """按标题激活窗口。返回 {hwnd, activated} 或 None。"""
    hwnd = windows.find_window(title, exact=exact)
    if hwnd is None:
        return None
    return {"hwnd": hwnd, "activated": windows.activate(hwnd)}


def windows_list(include_invisible: bool = False) -> list:
    return [{"hwnd": h, "title": t, "class": c}
            for h, t, c in windows.list_windows(include_invisible)]


def window_info(hwnd: int) -> dict:
    return windows.window_info(hwnd)


def window_action(hwnd: int, action: str) -> bool:
    """close / minimize / maximize / restore。"""
    if action == "close":
        return windows.close_window(hwnd)
    if action in ("minimize", "maximize", "restore"):
        return windows.show_state(hwnd, action)
    return False


def clip_get() -> str:
    return clipboard.get_text()


def clip_set(text: str) -> bool:
    return clipboard.set_text(text)
