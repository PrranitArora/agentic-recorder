"""Screenshots, with windows of blocked applications painted out."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import Callable

from PIL import Image, ImageDraw

from . import winapi as w

gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD),
    ]


w.user32.GetDC.restype = wintypes.HDC
w.user32.GetDC.argtypes = [wintypes.HWND]
w.user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                         wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                            ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteDC.argtypes = [wintypes.HDC]
SRCCOPY, CAPTUREBLT = 0x00CC0020, 0x40000000


def capture_rect(bbox: list[int]) -> Image.Image:
    """Copy one rectangle of the screen. Much cheaper than grabbing every monitor."""
    left, top, right, bottom = bbox
    width, height = right - left, bottom - top
    screen_dc = w.user32.GetDC(None)
    mem_dc = gdi32.CreateCompatibleDC(screen_dc)
    bitmap = gdi32.CreateCompatibleBitmap(screen_dc, width, height)
    old = gdi32.SelectObject(mem_dc, bitmap)
    try:
        if not gdi32.BitBlt(mem_dc, 0, 0, width, height, screen_dc, left, top, SRCCOPY | CAPTUREBLT):
            raise OSError("BitBlt failed (screen locked or protected)")
        header = BITMAPINFOHEADER()
        header.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        header.biWidth, header.biHeight = width, -height  # negative: top-down rows
        header.biPlanes, header.biBitCount = 1, 32
        buf = ctypes.create_string_buffer(width * height * 4)
        gdi32.SelectObject(mem_dc, old)
        if gdi32.GetDIBits(mem_dc, bitmap, 0, height, buf, ctypes.byref(header), 0) != height:
            raise OSError("GetDIBits failed")
        return Image.frombuffer("RGB", (width, height), buf, "raw", "BGRX", 0, 1)
    finally:
        gdi32.SelectObject(mem_dc, old)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(mem_dc)
        w.user32.ReleaseDC(None, screen_dc)


def blocked_mask(bbox: list[int], is_blocked: Callable[[str, str], bool]) -> tuple[int, Image.Image | None]:
    """Find where a blocked window is the topmost thing visible inside `bbox`.

    Returns the number of blocked windows on screen and a coarse mask (white
    where a blocked window shows), or (0, None) when there is nothing to hide.
    Windows are painted back to front, so a blocked window hidden behind
    another window is not masked and the window in front stays visible.
    """
    windows: list[tuple[list[int], bool]] = []

    def _each(hwnd, _lparam):
        if not w.user32.IsWindowVisible(hwnd) or w.user32.IsIconic(hwnd) or w.is_cloaked(hwnd):
            return True
        rect = w.window_bounds(hwnd)
        if rect[2] <= bbox[0] or rect[0] >= bbox[2] or rect[3] <= bbox[1] or rect[1] >= bbox[3]:
            return True
        if rect[2] - rect[0] < 2 or rect[3] - rect[1] < 2:
            return True
        title = w.window_text(hwnd)
        exe = w.exe_path_for_pid(w.window_pid(hwnd))
        if not title and not exe:
            return True
        windows.append((rect, is_blocked(exe, title)))
        return True

    w.user32.EnumWindows(w.WNDENUMPROC(_each), 0)
    count = sum(1 for _, blocked in windows if blocked)
    if not count:
        return 0, None

    # Coarse occupancy mask at 1/8 scale: paint back to front, blocked = 255.
    scale = 8
    mw = max(1, (bbox[2] - bbox[0]) // scale)
    mh = max(1, (bbox[3] - bbox[1]) // scale)
    mask = Image.new("L", (mw, mh), 0)
    draw = ImageDraw.Draw(mask)
    for rect, blocked in reversed(windows):
        x0, y0 = rect[0] - bbox[0], rect[1] - bbox[1]
        x1, y1 = rect[2] - bbox[0], rect[3] - bbox[1]
        if blocked:  # round outwards so no edge of a blocked window shows
            box = [x0 // scale - 1, y0 // scale - 1, -(-x1 // scale), -(-y1 // scale)]
        else:  # round inwards so a window in front never unmasks too much
            box = [-(-x0 // scale), -(-y0 // scale), x1 // scale - 1, y1 // scale - 1]
            if box[2] < box[0] or box[3] < box[1]:
                continue
        draw.rectangle(box, fill=255 if blocked else 0)
    if mask.getbbox() is None:
        return 0, None
    return count, mask


def video_outputs() -> list[dict]:
    """Displays that can be captured as video, with their position on the desktop."""
    import dxcam

    outputs = []
    factory = getattr(dxcam, "__factory")
    for device_index, device_outputs in enumerate(factory.outputs):
        for output_index, output in enumerate(device_outputs):
            c = output.desc.DesktopCoordinates
            outputs.append({"device": device_index, "index": output_index,
                            "bounds": [c.left, c.top, c.right, c.bottom]})
    return outputs


def grab(bbox: list[int], is_blocked: Callable[[str, str], bool] | None = None) -> tuple[Image.Image, int]:
    """Capture a screen rectangle. Returns the image and how many regions were masked."""
    image = capture_rect(bbox)
    masked = 0
    if is_blocked is not None:
        masked, mask = blocked_mask(bbox, is_blocked)
        if mask is not None:
            full = mask.resize(image.size, Image.NEAREST)
            black = Image.new("RGB", image.size, (0, 0, 0))
            image = Image.composite(black, image, full)
    return image, masked
