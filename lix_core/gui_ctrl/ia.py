"""IAccessible 元素层：Windows Active Accessibility 控件树识别与操控。

与 uia.py 并列，但实现方式不同：
- UIA 依赖 UIAutomationCore.dll 的 CLSID 注册，本机实测未注册，不可用；
- IAccessible 是 OleAcc.dll 提供的 COM 接口，系统自带，本机 19/19 窗口可用。

实现要点（勘察阶段实测确认）：
1. 直接调 vtable 方法，不走 IDispatch::Invoke——Invoke 的参数传递在 x64 上极易出错。
2. VARIANT 在 x64 上是 16 字节，VT_I4 占 4 字节，不能 memmove 8 字节。
3. IAccessible 所有属性方法都要传 child ID 参数（VARIANT），即使读根元素也要传 child=0。
4. 引用计数：每次 get_child 拿到的子元素指针要 AddRef，用完 Release，防止内存泄漏。
5. accLocation（取边界）在 vtable offset 17。

调用方通过 available() 判断可用性，不可用时抛 IAUnavailable，由 desktop.py 降级到窗口树。
"""
from __future__ import annotations

import ctypes
from collections import deque
from typing import Optional


class IAUnavailable(Exception):
    """IAccessible 不可用，调用方应降级到窗口树。"""


# ── COM 常量与结构体 ────────────────────────────────────────────────

_IID_IACCESSIBLE = "{618736E0-3C3D-11CF-810C-00AA00389B71}"

# IAccessible vtable 偏移量（x64，每槽 8 字节）
# 0-6: IUnknown + IDispatch
# 7:  get_accParent
# 8:  get_accChildCount
# 9:  get_accChild
# 10: get_accName
# 11: get_accValue
# 12: get_accDescription
# 13: get_accRole
# 14: get_accState
# 15: get_accHelp
# 16: get_accKeyboardShortcut
# 17: accLocation
# 18: accNavigate
# 19: accHitTest
# 20: accDoDefaultAction

_OFF_CHILD_COUNT = 8
_OFF_CHILD = 9
_OFF_NAME = 10
_OFF_ROLE = 13
_OFF_LOCATION = 17

# VARIANT 类型码
_VT_I4 = 3
_VT_BSTR = 8


class VARIANT(ctypes.Structure):
    """x64 Windows VARIANT，16 字节。"""
    _fields_ = [
        ("vt", ctypes.c_ushort),
        ("wReserved1", ctypes.c_ushort),
        ("wReserved2", ctypes.c_ushort),
        ("wReserved3", ctypes.c_ushort),
        ("_union", ctypes.c_byte * 8),
    ]


class EXCEPINFO(ctypes.Structure):
    _fields_ = [
        ("scode", ctypes.c_long),
        ("bstrSource", ctypes.c_void_p),
        ("bstrDescription", ctypes.c_void_p),
        ("bstrHelpFile", ctypes.c_void_p),
        ("dwHelpContext", ctypes.c_ulong),
        ("pfnDeferredFillIn", ctypes.c_void_p),
    ]


# ── 模块级状态 ──────────────────────────────────────────────────────

_oleacc = None
_oleaut32 = None
_comtypes_guid = None
_available = None


def _init_libs():
    """加载 OleAcc 与 OleAut32，解析 IID_IAccessible。"""
    global _oleacc, _oleaut32, _comtypes_guid
    if _oleacc is not None:
        return True
    try:
        _oleacc = ctypes.WinDLL("OleAcc", use_last_error=True)
        _oleacc.AccessibleObjectFromWindow.restype = ctypes.c_long
        _oleacc.AccessibleObjectFromWindow.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p)]

        _oleaut32 = ctypes.WinDLL("OleAut32", use_last_error=True)
        _oleaut32.SysFreeString.argtypes = [ctypes.c_void_p]

        import comtypes
        _comtypes_guid = comtypes.GUID(_IID_IACCESSIBLE)
        return True
    except Exception:
        return False


def available() -> bool:
    """IAccessible 是否可用（首次调用会尝试加载库并探测一个前台窗口）。"""
    global _available
    if _available is not None:
        return _available
    if not _init_libs():
        _available = False
        return False
    try:
        import win32gui
        fg = win32gui.GetForegroundWindow()
        if fg:
            acc = get_element(fg)
            release(acc)
            _available = True
        else:
            _available = False
    except Exception:
        _available = False
    return _available


# ── 元素获取与引用计数 ───────────────────────────────────────────────

def get_element(hwnd: int) -> Optional[int]:
    """从窗口句柄取 IAccessible 根元素。返回指针（整数），需 release 释放。

    不可用时返回 None。
    """
    if not _init_libs():
        return None
    iid_ptr = ctypes.cast(ctypes.byref(_comtypes_guid), ctypes.c_void_p)
    p_acc = ctypes.c_void_p()
    p_var = ctypes.c_void_p()
    hr = _oleacc.AccessibleObjectFromWindow(
        ctypes.c_void_p(hwnd), 0, iid_ptr,
        ctypes.byref(p_acc), ctypes.byref(p_var))
    if hr == 0 and p_acc.value:
        # AddRef：AccessibleObjectFromWindow 返回的引用需要自己持有
        _add_ref(p_acc.value)
        return p_acc.value
    return None


def _add_ref(ptr: int) -> bool:
    """对 COM 指针 AddRef。vtable offset 1。"""
    try:
        acc_c = ctypes.c_void_p(ptr)
        vtable = ctypes.c_void_p.from_address(acc_c.value)
        addref_fn = ctypes.c_void_p.from_address(
            vtable.value + 1 * ctypes.sizeof(ctypes.c_void_p))
        addref_c = ctypes.CFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p)(addref_fn.value)
        return addref_c(int(ptr)) > 0
    except Exception:
        return False


def release(ptr: int) -> bool:
    """对 COM 指针 Release。vtable offset 2。"""
    if not ptr:
        return True
    try:
        acc_c = ctypes.c_void_p(ptr)
        vtable = ctypes.c_void_p.from_address(acc_c.value)
        release_fn = ctypes.c_void_p.from_address(
            vtable.value + 2 * ctypes.sizeof(ctypes.c_void_p))
        release_c = ctypes.CFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p)(release_fn.value)
        return release_c(int(ptr)) >= 0
    except Exception:
        return False


def _make_child_var(child_id: int = 0) -> VARIANT:
    """构造 child ID 的 VARIANT (VT_I4)。"""
    v = VARIANT()
    v.vt = _VT_I4
    i4 = ctypes.c_int(child_id)
    ctypes.memmove(ctypes.addressof(v) + 8, ctypes.byref(i4), 4)
    return v


def _call_vtable(ptr: int, offset: int, args=None):
    """调 vtable 方法。args 是 (VARIANT*, 额外参数) 的元组。

    返回 (hr, 输出值)。输出值可能是 int、str 或 COM 指针。
    """
    acc_c = ctypes.c_void_p(ptr)
    vtable = ctypes.c_void_p.from_address(acc_c.value)
    fn_ptr = ctypes.c_void_p.from_address(
        vtable.value + offset * ctypes.sizeof(ctypes.c_void_p))

    if offset == _OFF_CHILD_COUNT:
        # HRESULT get_accChildCount(LONG* pcount)
        fn = ctypes.CFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)(fn_ptr.value)
        count = ctypes.c_long(0)
        hr = fn(int(ptr), ctypes.byref(count))
        return hr, count.value

    elif offset == _OFF_NAME:
        # HRESULT get_accName(VARIANT childID, BSTR* pszName)
        fn = ctypes.CFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p,
            ctypes.POINTER(VARIANT), ctypes.c_void_p)(fn_ptr.value)
        child = _make_child_var(0)
        bstr = ctypes.c_void_p()
        hr = fn(int(ptr), ctypes.byref(child), ctypes.byref(bstr))
        if hr == 0 and bstr.value:
            s = ctypes.wstring_at(bstr.value)
            _oleaut32.SysFreeString(bstr.value)
            return hr, s
        return hr, None

    elif offset == _OFF_ROLE:
        # HRESULT get_accRole(VARIANT childID, VARIANT* pvarRole)
        fn = ctypes.CFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p,
            ctypes.POINTER(VARIANT), ctypes.POINTER(VARIANT))(fn_ptr.value)
        child = _make_child_var(0)
        role = VARIANT()
        hr = fn(int(ptr), ctypes.byref(child), ctypes.byref(role))
        return hr, _read_variant(role)

    elif offset == _OFF_CHILD:
        # HRESULT get_accChild(VARIANT childID, IDispatch** ppdispChild)
        fn = ctypes.CFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p,
            ctypes.POINTER(VARIANT), ctypes.c_void_p)(fn_ptr.value)
        child_id = args.get("child_id", 0) if args else 0
        child = _make_child_var(child_id)
        p_disp = ctypes.c_void_p()
        hr = fn(int(ptr), ctypes.byref(child), ctypes.byref(p_disp))
        if hr == 0 and p_disp.value:
            _add_ref(p_disp.value)
            return hr, p_disp.value
        return hr, None

    elif offset == _OFF_LOCATION:
        # HRESULT accLocation(LONG* px, LONG* py, LONG* pcx, LONG* pcy, VARIANT childID)
        fn = ctypes.CFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_void_p,
            VARIANT)(fn_ptr.value)
        child = _make_child_var(0)
        x = ctypes.c_long(0)
        y = ctypes.c_long(0)
        cx = ctypes.c_long(0)
        cy = ctypes.c_long(0)
        hr = fn(int(ptr), ctypes.byref(x), ctypes.byref(y),
                ctypes.byref(cx), ctypes.byref(cy), child)
        if hr == 0:
            return hr, (x.value, y.value, cx.value, cy.value)
        return hr, None

    return -1, None


def _read_variant(v: VARIANT):
    """从 VARIANT 结构体读取值。"""
    vt = v.vt
    if vt == _VT_I4:
        i4 = ctypes.c_int.from_address(ctypes.addressof(v) + 8)
        return i4.value
    if vt == _VT_BSTR:
        bstr = ctypes.c_void_p.from_address(ctypes.addressof(v) + 8)
        s = ctypes.wstring_at(bstr.value) if bstr.value else ""
        _oleaut32.SysFreeString(bstr.value)
        return s
    return None


# ── 元素属性 ────────────────────────────────────────────────────────

def element_name(ptr: int) -> Optional[str]:
    """元素名称。"""
    if not ptr:
        return None
    hr, val = _call_vtable(ptr, _OFF_NAME)
    if hr != 0:
        return None
    return val


def element_role(ptr: int) -> Optional[int]:
    """元素角色码（9 = ROLE_SYSTEM_WINDOW，27 = ROLE_SYSTEM_PANE 等）。"""
    if not ptr:
        return None
    hr, val = _call_vtable(ptr, _OFF_ROLE)
    if hr != 0:
        return None
    return val


def element_child_count(ptr: int) -> Optional[int]:
    """子元素数量。"""
    if not ptr:
        return None
    hr, val = _call_vtable(ptr, _OFF_CHILD_COUNT)
    if hr != 0:
        return None
    return val


def get_child(ptr: int, child_id: int = 0) -> Optional[int]:
    """取第 child_id 个子元素。返回指针，需 release 释放。"""
    if not ptr:
        return None
    hr, val = _call_vtable(ptr, _OFF_CHILD, {"child_id": child_id})
    if hr != 0:
        return None
    return val


def element_bounds(ptr: int) -> Optional[tuple]:
    """元素边界 (left, top, width, height)。"""
    if not ptr:
        return None
    hr, val = _call_vtable(ptr, _OFF_LOCATION)
    if hr != 0:
        return None
    return val


def element_center(ptr: int) -> Optional[tuple]:
    """元素中心坐标 (x, y)。"""
    b = element_bounds(ptr)
    if not b:
        return None
    left, top, cx, cy = b
    return (left + cx // 2, top + cy // 2)


# ── 查找 ────────────────────────────────────────────────────────────

def _match(ptr: int, name: Optional[str], role: Optional[int]) -> bool:
    """检查元素是否匹配查找条件。"""
    if name is not None:
        el_name = element_name(ptr)
        if el_name is None or el_name != name:
            return False
    if role is not None:
        el_role = element_role(ptr)
        if el_role is None or el_role != role:
            return False
    return True


def _children(ptr: int):
    """取元素的所有子元素指针列表（已 AddRef，调用方负责 release）。"""
    out = []
    count = element_child_count(ptr)
    if not count:
        return out
    for i in range(count):
        child = get_child(ptr, i)
        if child:
            out.append(child)
    return out


def find_element(hwnd: Optional[int] = None, name: Optional[str] = None,
                 role: Optional[int] = None, max_depth: int = 10):
    """在控件树中按属性查找元素，BFS 遍历。

    hwnd:  从该窗口开始（None 则取前台窗口）
    name:  控件名称精确匹配
    role:  角色码精确匹配
    返回元素指针（需 release 释放），找不到返回 None。
    """
    if not available():
        raise IAUnavailable()
    if hwnd is None:
        import win32gui
        hwnd = win32gui.GetForegroundWindow()
    root = get_element(hwnd)
    if root is None:
        return None

    try:
        q = deque([(root, 0)])
        while q:
            el, depth = q.popleft()
            if depth > max_depth:
                release(el)
                continue
            if _match(el, name, role):
                # 命中：返回根到命中元素的路径上所有节点（只保留命中节点）
                # 注意：BFS 里其他节点要 release
                found = el
                # 清空队列中未处理的节点
                for pending, _ in q:
                    release(pending)
                q.clear()
                return found
            children = _children(el)
            release(el)  # 当前节点用完，释放
            for c in children:
                q.append((c, depth + 1))
    except Exception:
        release(root)
        return None

    # 没找到，释放根
    release(root)
    return None


def click_element(ptr: int) -> Optional[tuple]:
    """点击 IAccessible 元素中心，返回点击坐标。不可用时抛 IAUnavailable。"""
    if not available():
        raise IAUnavailable()
    from . import mouse
    c = element_center(ptr)
    if not c:
        return None
    mouse.click(*c)
    return c


# ── 状态汇总 ────────────────────────────────────────────────────────

def status() -> dict:
    """IAccessible 层状态。"""
    return {
        "ia_available": available(),
        "ia_note": ("IAccessible 可用，走控件树" if available()
                    else "IAccessible 不可用"),
    }
