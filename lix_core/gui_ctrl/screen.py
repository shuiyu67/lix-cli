"""桌面感知层：截图、窗口截图与像素级视觉分析。

只依赖本机已验证可用的 mss / PIL / numpy / pyautogui / win32，
不引入 opencv 等重依赖。
"""
from __future__ import annotations

from typing import Optional, Tuple

import numpy as np
from PIL import Image

Point = Tuple[int, int]
Rect = Tuple[int, int, int, int]


def _monitors():
    """取显示器信息。走 mss，与截图、鼠标坐标同一坐标系。

    不用 GetSystemMetrics：mss 初始化会改变进程 DPI 感知，
    GetSystemMetrics 的返回值在截图前后会从逻辑尺寸跳成物理尺寸，
    导致坐标与截图对不上。
    """
    import mss
    with mss.mss() as sct:
        return sct.monitors


def screen_size() -> Point:
    """主屏幕物理像素尺寸 (宽, 高)，与截图、鼠标坐标一致。"""
    mons = _monitors()
    if len(mons) > 1:
        m = mons[1]
        return (int(m["width"]), int(m["height"]))
    return (0, 0)


def monitor_count() -> int:
    """显示器数量。"""
    return len(_monitors())


def _grab_to_pil(shot) -> Image.Image:
    """mss 的 BGRA 帧转成 PIL RGB。"""
    arr = np.frombuffer(shot.bgra, dtype=np.uint8)
    frame = arr.reshape(shot.height, shot.width, 4)
    return Image.fromarray(frame[:, :, :3].copy(), "RGB")


def capture_full() -> Image.Image:
    """全屏截图（主显示器）。"""
    import mss
    with mss.mss() as sct:
        return _grab_to_pil(sct.grab(sct.monitors[1]))


def capture_region(x: int, y: int, w: int, h: int) -> Image.Image:
    """按绝对坐标截取矩形区域。"""
    import mss
    with mss.mss() as sct:
        return _grab_to_pil(sct.grab({"left": x, "top": y, "width": w, "height": h}))


def capture_window(hwnd: int) -> Optional[Image.Image]:
    """截取指定窗口（含标题栏）。窗口无效或不可见时返回 None。"""
    import win32gui
    if not win32gui.IsWindow(hwnd):
        return None
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    w, h = right - left, bottom - top
    if w <= 0 or h <= 0:
        return None
    try:
        return capture_region(left, top, w, h)
    except Exception:
        return None


def save_shot(img: Image.Image, path: str) -> str:
    """存盘，便于调试与把画面交给 agent 看。"""
    img.save(path)
    return path


def find_image(template_path: str, threshold: float = 0.90,
               region: Optional[Rect] = None) -> Optional[Point]:
    """在屏幕上找图，返回中心坐标；找不到返回 None。

    template_path: 模板图路径（PNG/JPG）
    threshold:     匹配置信度 0~1
    region:        限定搜索区域 (x, y, w, h)，None 为全屏
    """
    try:
        import pyautogui
        box = pyautogui.locateOnScreen(template_path, region=region)
        if box is None:
            return None
        return (box.left + box.width // 2, box.top + box.height // 2)
    except Exception:
        return None


def find_all_images(template_path: str, threshold: float = 0.90,
                    region: Optional[Rect] = None) -> list:
    """在屏幕上找所有匹配位置，返回 [(中心x, 中心y), ...]。"""
    try:
        import pyautogui
        boxes = pyautogui.locateAllOnScreen(template_path, region=region)
        return [(b.left + b.width // 2, b.top + b.height // 2) for b in boxes]
    except Exception:
        return []


def find_color(color, tolerance: int = 10,
               region: Optional[Rect] = None) -> Optional[Point]:
    """在屏幕上找色，返回第一个命中坐标；找不到返回 None。

    color: (r, g, b)
    tolerance: 各通道允许偏差
    """
    try:
        img = capture_region(*region) if region else capture_full()
        arr = np.asarray(img, dtype=np.int16)
        t = np.array(color, dtype=np.int16)
        diff = np.abs(arr - t).max(axis=2)
        ys, xs = np.where(diff <= tolerance)
        if len(xs) == 0:
            return None
        return (int(xs[0]), int(ys[0]))
    except Exception:
        return None


def sample_color(x: int, y: int) -> Optional[Tuple[int, int, int]]:
    """取屏幕上某点的颜色 (r, g, b)。"""
    try:
        img = capture_region(x, y, 1, 1)
        return img.getpixel((0, 0))
    except Exception:
        return None
