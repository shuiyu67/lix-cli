"""Lix CLI 桌面 computer use 能力包。

分层：
- 感知层 screen：截图、找图、找色
- 操作层 mouse / keyboard：鼠标与键盘
- 系统层 windows / clipboard / uia / ia：窗口、剪贴板、UIA 元素树、IAccessible 控件树
组合层 desktop 把三层串成 agent 可直接调用的动作。

UIA 在本机不可用，IAccessible 可用。desktop 层按 UIA → IAccessible → 窗口树 三级降级。
"""
from . import screen, mouse, keyboard, windows, clipboard, uia, ia, desktop

__all__ = ["screen", "mouse", "keyboard", "windows",
           "clipboard", "uia", "ia", "desktop"]
