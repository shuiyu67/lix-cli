"""UIA 元素层：结构化控件树识别与操控。

本机 UIA 的 CLSID 可能未注册（已实测确认），此时实例创建失败。
这里把「尝试创建」「是否可用」与业务调用分开：不可用时抛 UIAUnavailable，
调用方据此降级到 windows.py 的窗口树，不会让整套能力瘫痪。
"""
from __future__ import annotations

import ctypes
from collections import deque
from typing import Optional


class UIAUnavailable(Exception):
    """UIA 不可用（本机未注册或创建失败），调用方应降级到窗口树。"""


_core = None
_avail = None


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]


_CLSID_UIA = "{FF48DBA4-60EF-4201-9A86-D820400E937E}"
_IID_IUIA = "{D9AE5A41-D256-4DB4-96E8-187C79645E46}"


def _try_init():
    """尝试创建 IUIAutomation 实例。成功返回实例，失败返回 None。"""
    global _core
    if _core is not None:
        return _core
    try:
        import comtypes.client

        ole32 = ctypes.WinDLL("ole32", use_last_error=True)
        ole32.CoInitializeEx.restype = ctypes.c_long
        ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        ole32.CLSIDFromString.restype = ctypes.c_long
        ole32.CLSIDFromString.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(_GUID)]
        ole32.CoCreateInstance.restype = ctypes.c_long
        ole32.CoCreateInstance.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint,
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]

        ole32.CoInitializeEx(None, 2)                       # COINIT_APARTMENTTHREADED
        cg, ig = _GUID(), _GUID()
        ole32.CLSIDFromString(_CLSID_UIA, ctypes.byref(cg))
        ole32.CLSIDFromString(_IID_IUIA, ctypes.byref(ig))
        p = ctypes.c_void_p()
        hr = ole32.CoCreateInstance(ctypes.byref(cg), None, 1,
                                    ctypes.byref(ig), ctypes.byref(p))
        if hr != 0 or not p.value:
            return None
        lib = comtypes.client.GetModule("UIAutomationCore.dll")
        core = comtypes.client.GetObject(p.value, interface=lib.IUIAutomation)
        _core = core
        return core
    except Exception:
        return None


def available() -> bool:
    """UIA 当前是否可用（首次调用会尝试创建）。"""
    global _avail
    if _avail is None:
        _avail = _try_init() is not None
    return _avail


def get_root():
    """UIA 根元素。不可用时抛 UIAUnavailable。"""
    if not available():
        raise UIAUnavailable()
    return _core.GetRootElement()


def from_handle(hwnd: int):
    """从窗口句柄取 UIA 元素。不可用时抛 UIAUnavailable。"""
    if not available():
        raise UIAUnavailable()
    return _core.ElementFromHandle(hwnd)


def _attr(el, name):
    try:
        return getattr(el, "Current" + name)
    except Exception:
        return None


def element_bounds(el) -> Optional[tuple]:
    """元素边界 (left, top, right, bottom)。"""
    try:
        b = el.CurrentBoundingRectangle
        return (b.left, b.top, b.right, b.bottom)
    except Exception:
        return None


def element_center(el) -> Optional[tuple]:
    """元素中心坐标。"""
    b = element_bounds(el)
    if not b:
        return None
    return ((b[0] + b[2]) // 2, (b[1] + b[3]) // 2)


def _match(el, name, control_type, automation_id) -> bool:
    if name is not None and _attr(el, "Name") != name:
        return False
    if control_type is not None and _attr(el, "ControlType") != control_type:
        return False
    if automation_id is not None and _attr(el, "AutomationId") != automation_id:
        return False
    return True


def _children(el):
    out = []
    try:
        c = el.GetFirstChildElement()
        while c is not None:
            out.append(c)
            c = c.GetNextSiblingElement()
    except Exception:
        pass
    return out


def find_element(hwnd: Optional[int] = None, name: Optional[str] = None,
                 control_type: Optional[str] = None,
                 automation_id: Optional[str] = None,
                 max_depth: int = 15):
    """按属性查找 UIA 元素，BFS 遍历。找不到返回 None。

    hwnd:         从该窗口开始（None 则从桌面根开始）
    name:         控件文本精确匹配
    control_type: 控件类型（Button / Edit / Window / ...）
    automation_id: 自动化 ID 精确匹配
    """
    if not available():
        raise UIAUnavailable()
    try:
        root = from_handle(hwnd) if hwnd else get_root()
    except Exception:
        return None
    q = deque([(root, 0)])
    while q:
        el, depth = q.popleft()
        if depth > max_depth:
            continue
        if _match(el, name, control_type, automation_id):
            return el
        for c in _children(el):
            q.append((c, depth + 1))
    return None


def click_element(el) -> Optional[tuple]:
    """点击 UIA 元素中心，返回点击坐标。不可用时抛 UIAUnavailable。"""
    if not available():
        raise UIAUnavailable()
    from . import mouse
    c = element_center(el)
    if not c:
        return None
    mouse.click(*c)
    return c
