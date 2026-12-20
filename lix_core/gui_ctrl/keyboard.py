"""键盘操作层：输入文本、按键、组合键。走 user32 SendInput，支持中文。"""
from __future__ import annotations

import ctypes
import time

_user32 = None


def _u():
    global _user32
    if _user32 is None:
        _user32 = ctypes.windll.user32
    return _user32


# ── INPUT 结构体（64 位 Windows 对齐）──
class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort),
                ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.c_void_p)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long),
                ("mouseData", ctypes.c_ulong), ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.c_void_p)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", ctypes.c_ulong), ("wParamL", ctypes.c_ushort),
                ("wParamH", ctypes.c_ushort), ("dwExtraInfo", ctypes.c_void_p)]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("u", _INPUT_UNION)]


INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0400
KEYEVENTF_EXTENDEDKEY = 0x0001

# ── 常用 VK 码 ──
_VK = {
    "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "shift": 0x10,
    "ctrl": 0x11, "alt": 0x12, "pause": 0x13, "capslock": 0x14,
    "esc": 0x1B, "space": 0x20, "pgup": 0x21, "pgdn": 0x22,
    "end": 0x23, "home": 0x24, "left": 0x25, "up": 0x26,
    "right": 0x27, "down": 0x28, "insert": 0x2D, "delete": 0x2E,
    "win": 0x5B, "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73,
    "f5": 0x74, "f6": 0x75, "f7": 0x76, "f8": 0x77, "f9": 0x78,
    "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
}
_EXTENDED = {0x25, 0x26, 0x27, 0x28, 0x21, 0x22, 0x23, 0x24, 0x2D, 0x2E, 0x5B}


def _send(inputs) -> int:
    """把一批 INPUT 通过 SendInput 发出，返回实际发送数量。"""
    arr = (INPUT * len(inputs))(*inputs)
    sent = _u().SendInput(len(inputs), ctypes.byref(arr), ctypes.sizeof(INPUT))
    return int(sent)


def key_down(vk: int) -> None:
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.u.ki.wVk = vk
    inp.u.ki.wScan = 0
    inp.u.ki.dwFlags = KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED else 0
    _send([inp])


def key_up(vk: int) -> None:
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.u.ki.wVk = vk
    inp.u.ki.wScan = 0
    inp.u.ki.dwFlags = KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED else 0)
    _send([inp])


def _resolve_vk(key: str) -> int:
    """把键名解析成 VK 码。支持单字符、VK 码数字、键名。"""
    key = key.strip().lower()
    if key in _VK:
        return _VK[key]
    if len(key) == 1:
        ch = key
        if ch.isdigit():
            return 0x30 + int(ch)
        if "a" <= ch <= "z":
            return 0x41 + (ord(ch) - ord("a"))
        if ch.isupper():
            return 0x41 + (ord(ch) - ord("A"))
        if ch == " ":
            return 0x20
        if ch in ",.;/`'[]\\-=":
            base = {" ": 0x20}.get(ch, 0)
            if base:
                return base
            return _VK_FROM_CHAR.get(ch, 0)
    return 0


_VK_FROM_CHAR = {
    "`": 0xC0, "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD,
    "\\": 0xDC, ";": 0xBA, "'": 0xB9, ",": 0xBC, ".": 0xBE, "/": 0xBF,
}


def press(key: str, delay: float = 0.03) -> None:
    """按下并释放一个键。key 可以是键名（enter/esc/f1）或单字符。"""
    vk = _resolve_vk(key)
    if vk == 0:
        type_text(key)
        return
    key_down(vk)
    time.sleep(delay)
    key_up(vk)


def type_text(text: str, delay: float = 0.02) -> int:
    """输入文本。用 UNICODE 事件，中文与特殊符号都支持。返回输入字符数。"""
    inputs = []
    for ch in text:
        code = ord(ch)
        for flags, vk, scan in ((0, 0, code), (KEYEVENTF_KEYUP, 0, code)):
            inp = INPUT()
            inp.type = INPUT_KEYBOARD
            inp.u.ki.wVk = vk
            inp.u.ki.wScan = code
            inp.u.ki.dwFlags = flags | KEYEVENTF_UNICODE
            inputs.append(inp)
    _send(inputs)
    return len(text)


def hotkey(keys: str, delay: float = 0.03) -> None:
    """组合键。keys 形如 "ctrl+c"、"alt+f4"、"shift+ctrl+s"。

    按从左到右的顺序：除最后一个键外全部按下，最后一个按下后释放，再逆序释放。
    """
    parts = [p.strip().lower() for p in keys.replace("，", "+").split("+") if p.strip()]
    if not parts:
        return
    vks = []
    for p in parts:
        vk = _resolve_vk(p)
        if vk == 0:
            # 非键名（如单字母），用 ASCII VK
            if len(p) == 1 and p.isascii():
                vk = _ascii_vk(p)
        if vk == 0:
            return
        vks.append(vk)
    for vk in vks[:-1]:
        key_down(vk)
        time.sleep(delay)
    key_down(vks[-1])
    time.sleep(delay)
    key_up(vks[-1])
    time.sleep(delay)
    for vk in reversed(vks[:-1]):
        key_up(vk)


def _ascii_vk(ch: str) -> int:
    if ch.isdigit():
        return 0x30 + int(ch)
    if "a" <= ch <= "z":
        return 0x41 + (ord(ch) - ord("a"))
    return 0
