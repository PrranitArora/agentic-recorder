"""Win32 declarations shared by the Windows modules. ctypes only, no extra packages."""

from __future__ import annotations

import ctypes
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
shcore = ctypes.WinDLL("shcore", use_last_error=True)

LRESULT = ctypes.c_ssize_t
HHOOK = ctypes.c_void_p
HWINEVENTHOOK = ctypes.c_void_p


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", wintypes.POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


class SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", wintypes.DWORD),
        ("BatteryFullLifeTime", wintypes.DWORD),
    ]


KEYBOARD_HOOKPROC = ctypes.WINFUNCTYPE(
    LRESULT, ctypes.c_int, wintypes.WPARAM, ctypes.POINTER(KBDLLHOOKSTRUCT)
)
MOUSE_HOOKPROC = ctypes.WINFUNCTYPE(
    LRESULT, ctypes.c_int, wintypes.WPARAM, ctypes.POINTER(MSLLHOOKSTRUCT)
)
WINEVENTPROC = ctypes.WINFUNCTYPE(
    None, HWINEVENTHOOK, wintypes.DWORD, wintypes.HWND, wintypes.LONG,
    wintypes.LONG, wintypes.DWORD, wintypes.DWORD,
)
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
MONITORENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT),
    wintypes.LPARAM,
)
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


def _sig(func, restype, *argtypes):
    func.restype = restype
    func.argtypes = list(argtypes)


_sig(user32.SetWindowsHookExW, HHOOK, ctypes.c_int, ctypes.c_void_p, wintypes.HINSTANCE, wintypes.DWORD)
_sig(user32.UnhookWindowsHookEx, wintypes.BOOL, HHOOK)
_sig(user32.CallNextHookEx, LRESULT, HHOOK, ctypes.c_int, wintypes.WPARAM, ctypes.c_void_p)
_sig(user32.SetWinEventHook, HWINEVENTHOOK, wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE,
     WINEVENTPROC, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD)
_sig(user32.UnhookWinEvent, wintypes.BOOL, HWINEVENTHOOK)
_sig(user32.GetMessageW, wintypes.BOOL, ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
_sig(user32.TranslateMessage, wintypes.BOOL, ctypes.POINTER(wintypes.MSG))
_sig(user32.DispatchMessageW, LRESULT, ctypes.POINTER(wintypes.MSG))
_sig(user32.PostThreadMessageW, wintypes.BOOL, wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_sig(user32.SetTimer, ctypes.c_size_t, wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p)
_sig(user32.GetForegroundWindow, wintypes.HWND)
_sig(user32.GetWindowTextW, ctypes.c_int, wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
_sig(user32.GetWindowTextLengthW, ctypes.c_int, wintypes.HWND)
_sig(user32.GetClassNameW, ctypes.c_int, wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
_sig(user32.GetWindowThreadProcessId, wintypes.DWORD, wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
_sig(user32.GetWindowRect, wintypes.BOOL, wintypes.HWND, ctypes.POINTER(wintypes.RECT))
_sig(user32.IsWindowVisible, wintypes.BOOL, wintypes.HWND)
_sig(user32.IsIconic, wintypes.BOOL, wintypes.HWND)
_sig(user32.EnumWindows, wintypes.BOOL, WNDENUMPROC, wintypes.LPARAM)
_sig(user32.EnumChildWindows, wintypes.BOOL, wintypes.HWND, WNDENUMPROC, wintypes.LPARAM)
_sig(user32.GetLastInputInfo, wintypes.BOOL, ctypes.POINTER(LASTINPUTINFO))
_sig(user32.MonitorFromWindow, wintypes.HMONITOR, wintypes.HWND, wintypes.DWORD)
_sig(user32.MonitorFromPoint, wintypes.HMONITOR, wintypes.POINT, wintypes.DWORD)
_sig(user32.GetMonitorInfoW, wintypes.BOOL, wintypes.HMONITOR, ctypes.POINTER(MONITORINFOEXW))
_sig(user32.EnumDisplayMonitors, wintypes.BOOL, wintypes.HDC, ctypes.c_void_p, MONITORENUMPROC, wintypes.LPARAM)
_sig(user32.GetSystemMetrics, ctypes.c_int, ctypes.c_int)
_sig(user32.OpenInputDesktop, wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_sig(user32.SwitchDesktop, wintypes.BOOL, wintypes.HANDLE)
_sig(user32.CloseDesktop, wintypes.BOOL, wintypes.HANDLE)
_sig(user32.RegisterClassW, wintypes.ATOM, ctypes.POINTER(WNDCLASSW))
_sig(user32.CreateWindowExW, wintypes.HWND, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
     wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND,
     wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID)
_sig(user32.DefWindowProcW, LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
_sig(user32.AddClipboardFormatListener, wintypes.BOOL, wintypes.HWND)
_sig(user32.GetClipboardSequenceNumber, wintypes.DWORD)
_sig(user32.IsClipboardFormatAvailable, wintypes.BOOL, wintypes.UINT)
_sig(user32.GetKeyboardLayout, wintypes.HKL, wintypes.DWORD)
_sig(user32.WindowFromPoint, wintypes.HWND, wintypes.POINT)
_sig(user32.GetAncestor, wintypes.HWND, wintypes.HWND, wintypes.UINT)
_sig(kernel32.GetModuleHandleW, wintypes.HMODULE, wintypes.LPCWSTR)
_sig(kernel32.GetCurrentThreadId, wintypes.DWORD)
_sig(kernel32.GetTickCount, wintypes.DWORD)
_sig(kernel32.OpenProcess, wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_sig(kernel32.CloseHandle, wintypes.BOOL, wintypes.HANDLE)
_sig(kernel32.QueryFullProcessImageNameW, wintypes.BOOL, wintypes.HANDLE, wintypes.DWORD,
     wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
_sig(kernel32.GetSystemPowerStatus, wintypes.BOOL, ctypes.POINTER(SYSTEM_POWER_STATUS))
_sig(kernel32.GetUserDefaultLocaleName, ctypes.c_int, wintypes.LPWSTR, ctypes.c_int)
_sig(dwmapi.DwmGetWindowAttribute, ctypes.c_long, wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
_sig(shcore.GetDpiForMonitor, ctypes.c_long, wintypes.HMONITOR, ctypes.c_int,
     ctypes.POINTER(wintypes.UINT), ctypes.POINTER(wintypes.UINT))

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_TIMER = 0x0113
WM_QUIT = 0x0012
WM_CLIPBOARDUPDATE = 0x031D
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0100, 0x0101, 0x0104, 0x0105
WM_MOUSEMOVE = 0x0200
LLKHF_INJECTED = 0x10
LLKHF_LOWER_IL_INJECTED = 0x02
LLMHF_INJECTED = 0x01
LLMHF_LOWER_IL_INJECTED = 0x02
EVENT_SYSTEM_FOREGROUND = 0x0003
EVENT_SYSTEM_MINIMIZEEND = 0x0017
EVENT_OBJECT_FOCUS = 0x8005
EVENT_OBJECT_NAMECHANGE = 0x800C
WINEVENT_OUTOFCONTEXT = 0x0000
WINEVENT_SKIPOWNPROCESS = 0x0002
OBJID_WINDOW = 0
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14
MONITOR_DEFAULTTONEAREST = 2
HWND_MESSAGE = wintypes.HWND(-3)


_sig(user32.ToUnicodeEx, ctypes.c_int, wintypes.UINT, wintypes.UINT, ctypes.c_char_p, wintypes.LPWSTR,
     ctypes.c_int, wintypes.UINT, wintypes.HKL)
_sig(user32.GetKeyState, ctypes.c_short, ctypes.c_int)


def key_text(vk: int, scan: int, shift: bool, hwnd: int) -> str:
    """The character a key press produces in the foreground window's keyboard layout.

    Dead keys and input-method composition are not followed, so accented and
    non-Latin text typed through them comes out incomplete.
    """
    state = bytearray(256)
    if shift:
        state[0x10] = 0x80
    if user32.GetKeyState(0x14) & 1:      # Caps Lock
        state[0x14] = 0x01
    layout = user32.GetKeyboardLayout(user32.GetWindowThreadProcessId(hwnd, None) if hwnd else 0)
    buffer = ctypes.create_unicode_buffer(8)
    n = user32.ToUnicodeEx(vk, scan, bytes(state), buffer, 8, 0x4, layout)   # 0x4: leave keyboard state alone
    return buffer.value[:n] if n > 0 else ""


def set_dpi_aware() -> None:
    """Make coordinates physical pixels, so hooks, windows and screenshots agree."""
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # per-monitor v2
    except (AttributeError, OSError):
        try:
            shcore.SetProcessDpiAwareness(2)
        except (AttributeError, OSError):
            pass


_exe_cache: dict[int, str] = {}


def exe_path_for_pid(pid: int) -> str:
    """Full path of a process's executable, or '' if it cannot be read."""
    if pid in _exe_cache:
        return _exe_cache[pid]
    path = ""
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if handle:
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(len(buf))
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                path = buf.value
        finally:
            kernel32.CloseHandle(handle)
    if len(_exe_cache) > 2000:
        _exe_cache.clear()
    _exe_cache[pid] = path
    return path


def window_text(hwnd) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def window_class(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def window_pid(hwnd) -> int:
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def window_bounds(hwnd) -> list[int]:
    """Visible bounds of a window in physical screen pixels: [left, top, right, bottom]."""
    rect = wintypes.RECT()
    hr = dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rect), ctypes.sizeof(rect))
    if hr != 0:
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return [rect.left, rect.top, rect.right, rect.bottom]


def is_cloaked(hwnd) -> bool:
    cloaked = wintypes.DWORD(0)
    dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
    return cloaked.value != 0


def real_app_pid(hwnd, pid: int, exe: str) -> int:
    """Store apps are hosted by ApplicationFrameHost; find the real process."""
    if not exe.lower().endswith("applicationframehost.exe"):
        return pid
    found = [pid]

    def _each(child, _lparam):
        child_pid = window_pid(child)
        if child_pid and child_pid != pid:
            found[0] = child_pid
            return False
        return True

    user32.EnumChildWindows(hwnd, WNDENUMPROC(_each), 0)
    return found[0]


def describe_window(hwnd) -> dict:
    """Application and window details for a window handle."""
    if not hwnd:
        return {"hwnd": 0, "pid": 0, "exe_path": "", "title": "", "class": "", "bounds": [0, 0, 0, 0]}
    pid = window_pid(hwnd)
    exe = exe_path_for_pid(pid)
    real_pid = real_app_pid(hwnd, pid, exe)
    if real_pid != pid:
        pid, exe = real_pid, exe_path_for_pid(real_pid)
    return {
        "hwnd": int(hwnd),
        "pid": pid,
        "exe_path": exe,
        "title": window_text(hwnd),
        "class": window_class(hwnd),
        "bounds": window_bounds(hwnd),
    }


def window_at_point(x: int, y: int) -> dict:
    """The top-level window under a screen point."""
    hwnd = user32.WindowFromPoint(wintypes.POINT(x, y))
    root = user32.GetAncestor(hwnd, 2) if hwnd else None  # GA_ROOT
    return describe_window(root or hwnd)


def monitor_for_window(hwnd) -> dict:
    """Bounds and scale of the monitor a window is on."""
    mon = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
    return _monitor_info(mon)


def monitor_for_point(x: int, y: int) -> dict:
    mon = user32.MonitorFromPoint(wintypes.POINT(x, y), MONITOR_DEFAULTTONEAREST)
    return _monitor_info(mon)


def _monitor_info(mon) -> dict:
    info = MONITORINFOEXW()
    info.cbSize = ctypes.sizeof(MONITORINFOEXW)
    user32.GetMonitorInfoW(mon, ctypes.byref(info))
    dpi_x, dpi_y = wintypes.UINT(96), wintypes.UINT(96)
    try:
        shcore.GetDpiForMonitor(mon, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y))
    except OSError:
        pass
    r = info.rcMonitor
    return {
        "id": info.szDevice.replace("\\\\.\\", ""),
        "bounds": [r.left, r.top, r.right, r.bottom],
        "width": r.right - r.left,
        "height": r.bottom - r.top,
        "scale": round(dpi_x.value / 96.0, 2),
        "primary": bool(info.dwFlags & 1),
    }


def all_monitors() -> list[dict]:
    monitors: list[dict] = []

    def _each(mon, _hdc, _rect, _lparam):
        monitors.append(_monitor_info(mon))
        return True

    user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(_each), 0)
    return monitors


def virtual_screen() -> list[int]:
    left, top = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
    return [left, top, left + user32.GetSystemMetrics(78), top + user32.GetSystemMetrics(79)]


def last_input_tick() -> int:
    info = LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(LASTINPUTINFO)
    user32.GetLastInputInfo(ctypes.byref(info))
    return info.dwTime


def idle_seconds() -> float:
    """Seconds since the last keyboard or mouse input anywhere on the system."""
    delta = (kernel32.GetTickCount() - last_input_tick()) & 0xFFFFFFFF
    return delta / 1000.0


def desktop_locked() -> bool:
    """True while the lock screen or another secure desktop is showing."""
    desk = user32.OpenInputDesktop(0, False, 0x0100)  # DESKTOP_SWITCHDESKTOP
    if not desk:
        return True
    try:
        return not user32.SwitchDesktop(desk)
    finally:
        user32.CloseDesktop(desk)
