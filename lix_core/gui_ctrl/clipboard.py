"""剪贴板层：文本读写。走 win32clipboard。"""
from __future__ import annotations

import win32clipboard
import win32con


def _safe_close(func):
    try:
        func()
    except Exception:
        pass


def get_text() -> str:
    """取剪贴板文本，失败或空返回空串。"""
    try:
        win32clipboard.OpenClipboard()
        return win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT) or ""
    except Exception:
        return ""
    finally:
        _safe_close(win32clipboard.CloseClipboard)


def set_text(text: str) -> bool:
    """写入剪贴板文本。"""
    try:
        win32clipboard.OpenClipboard()
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
        return True
    except Exception:
        return False
    finally:
        _safe_close(win32clipboard.CloseClipboard)


def clear() -> bool:
    """清空剪贴板。"""
    try:
        win32clipboard.OpenClipboard()
        win32clipboard.EmptyClipboard()
        return True
    except Exception:
        return False
    finally:
        _safe_close(win32clipboard.CloseClipboard)
