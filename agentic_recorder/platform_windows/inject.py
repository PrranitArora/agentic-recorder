"""Synthetic input for the self-test. Windows marks these events as injected."""

from __future__ import annotations

import ctypes
from ctypes import wintypes

from . import winapi as w

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
MOUSEEVENTF_MOVE, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0001, 0x0002, 0x0004
MOUSEEVENTF_ABSOLUTE, MOUSEEVENTF_VIRTUALDESK = 0x8000, 0x4000
KEYEVENTF_KEYUP = 0x0002


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


w.user32.SendInput.restype = wintypes.UINT
w.user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
w.user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
w.user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]


def _send(*inputs: INPUT) -> int:
    array = (INPUT * len(inputs))(*inputs)
    return w.user32.SendInput(len(inputs), array, ctypes.sizeof(INPUT))


def key(vk: int, down: bool) -> int:
    item = INPUT(type=INPUT_KEYBOARD)
    item.ki = KEYBDINPUT(vk, 0, 0 if down else KEYEVENTF_KEYUP, 0, 0)
    return _send(item)


def _absolute(x: int, y: int) -> tuple[int, int]:
    left, top, right, bottom = w.virtual_screen()
    # Add half a unit so rounding inside Windows lands on the intended pixel.
    nx = int((x - left) * 65536 / (right - left)) + int(65536 / (right - left) / 2)
    ny = int((y - top) * 65536 / (bottom - top)) + int(65536 / (bottom - top) / 2)
    return nx, ny


def mouse_move(x: int, y: int) -> int:
    nx, ny = _absolute(x, y)
    item = INPUT(type=INPUT_MOUSE)
    item.mi = MOUSEINPUT(nx, ny, 0, MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, 0, 0)
    return _send(item)


def mouse_button(x: int, y: int, down: bool) -> int:
    nx, ny = _absolute(x, y)
    flag = MOUSEEVENTF_LEFTDOWN if down else MOUSEEVENTF_LEFTUP
    item = INPUT(type=INPUT_MOUSE)
    item.mi = MOUSEINPUT(nx, ny, 0, flag | MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, 0, 0)
    return _send(item)


def cursor_pos() -> tuple[int, int]:
    point = wintypes.POINT()
    w.user32.GetCursorPos(ctypes.byref(point))
    return point.x, point.y


def set_cursor(x: int, y: int) -> None:
    w.user32.SetCursorPos(x, y)
