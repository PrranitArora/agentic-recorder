"""Touchpad gestures, read from the touchpad itself.

Keyboard and mouse hooks never see two-finger scrolling or pinching in
applications that read the touchpad directly (browsers, File Explorer, most
modern apps). This module asks Windows for the touchpad's raw reports and turns
them into gestures: how many fingers, how far they moved, whether they spread.

One finger is ordinary pointer movement, which the mouse hook already records,
so only gestures with two or more fingers are reported.

Run `python -m agentic_recorder.platform_windows.touchpad` to watch gestures live.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes

from . import winapi as w

hid = ctypes.WinDLL("hid")

WM_INPUT = 0x00FF
RID_INPUT = 0x10000003
RIDI_PREPARSEDDATA = 0x20000005
RIDEV_INPUTSINK = 0x00000100
RIM_TYPEHID = 2
HIDP_INPUT = 0
HIDP_STATUS_SUCCESS = 0x00110000
PAGE_GENERIC, PAGE_DIGITIZER = 0x01, 0x0D
USAGE_X, USAGE_Y = 0x30, 0x31
USAGE_TOUCHPAD, USAGE_TIP, USAGE_CONTACT_ID, USAGE_CONTACT_COUNT = 0x05, 0x42, 0x51, 0x54
GESTURE_GAP_NS = 150_000_000
MIN_TRAVEL = 0.01          # of the pad's width: below this a two-finger touch is a tap, not a gesture


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [("usUsagePage", wintypes.USHORT), ("usUsage", wintypes.USHORT),
                ("dwFlags", wintypes.DWORD), ("hwndTarget", wintypes.HWND)]


class RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [("dwType", wintypes.DWORD), ("dwSize", wintypes.DWORD),
                ("hDevice", wintypes.HANDLE), ("wParam", wintypes.WPARAM)]


class HIDP_CAPS(ctypes.Structure):
    _fields_ = [("Usage", wintypes.USHORT), ("UsagePage", wintypes.USHORT),
                ("InputReportByteLength", wintypes.USHORT), ("OutputReportByteLength", wintypes.USHORT),
                ("FeatureReportByteLength", wintypes.USHORT), ("Reserved", wintypes.USHORT * 17),
                ("NumberLinkCollectionNodes", wintypes.USHORT), ("NumberInputButtonCaps", wintypes.USHORT),
                ("NumberInputValueCaps", wintypes.USHORT), ("NumberInputDataIndices", wintypes.USHORT),
                ("NumberOutputButtonCaps", wintypes.USHORT), ("NumberOutputValueCaps", wintypes.USHORT),
                ("NumberOutputDataIndices", wintypes.USHORT), ("NumberFeatureButtonCaps", wintypes.USHORT),
                ("NumberFeatureValueCaps", wintypes.USHORT), ("NumberFeatureDataIndices", wintypes.USHORT)]


class HIDP_VALUE_CAPS(ctypes.Structure):
    _fields_ = [("UsagePage", wintypes.USHORT), ("ReportID", ctypes.c_ubyte), ("IsAlias", ctypes.c_ubyte),
                ("BitField", wintypes.USHORT), ("LinkCollection", wintypes.USHORT),
                ("LinkUsage", wintypes.USHORT), ("LinkUsagePage", wintypes.USHORT),
                ("IsRange", ctypes.c_ubyte), ("IsStringRange", ctypes.c_ubyte),
                ("IsDesignatorRange", ctypes.c_ubyte), ("IsAbsolute", ctypes.c_ubyte),
                ("HasNull", ctypes.c_ubyte), ("Reserved", ctypes.c_ubyte),
                ("BitSize", wintypes.USHORT), ("ReportCount", wintypes.USHORT),
                ("Reserved2", wintypes.USHORT * 5), ("UnitsExp", wintypes.ULONG), ("Units", wintypes.ULONG),
                ("LogicalMin", wintypes.LONG), ("LogicalMax", wintypes.LONG),
                ("PhysicalMin", wintypes.LONG), ("PhysicalMax", wintypes.LONG),
                ("UsageMin", wintypes.USHORT), ("UsageMax", wintypes.USHORT),
                ("StringMin", wintypes.USHORT), ("StringMax", wintypes.USHORT),
                ("DesignatorMin", wintypes.USHORT), ("DesignatorMax", wintypes.USHORT),
                ("DataIndexMin", wintypes.USHORT), ("DataIndexMax", wintypes.USHORT)]


w.user32.RegisterRawInputDevices.argtypes = [ctypes.POINTER(RAWINPUTDEVICE), wintypes.UINT, wintypes.UINT]
w.user32.RegisterRawInputDevices.restype = wintypes.BOOL
w.user32.GetRawInputData.argtypes = [wintypes.HANDLE, wintypes.UINT, ctypes.c_void_p,
                                     ctypes.POINTER(wintypes.UINT), wintypes.UINT]
w.user32.GetRawInputData.restype = wintypes.UINT
w.user32.GetRawInputDeviceInfoW.argtypes = [wintypes.HANDLE, wintypes.UINT, ctypes.c_void_p,
                                            ctypes.POINTER(wintypes.UINT)]
w.user32.GetRawInputDeviceInfoW.restype = wintypes.UINT
hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(HIDP_CAPS)]
hid.HidP_GetCaps.restype = ctypes.c_long
hid.HidP_GetValueCaps.argtypes = [ctypes.c_int, ctypes.POINTER(HIDP_VALUE_CAPS),
                                  ctypes.POINTER(wintypes.USHORT), ctypes.c_void_p]
hid.HidP_GetValueCaps.restype = ctypes.c_long
hid.HidP_GetUsageValue.argtypes = [ctypes.c_int, wintypes.USHORT, wintypes.USHORT, wintypes.USHORT,
                                   ctypes.POINTER(wintypes.ULONG), ctypes.c_void_p, ctypes.c_char_p, wintypes.ULONG]
hid.HidP_GetUsageValue.restype = ctypes.c_long
hid.HidP_GetUsages.argtypes = [ctypes.c_int, wintypes.USHORT, wintypes.USHORT, ctypes.POINTER(wintypes.USHORT),
                               ctypes.POINTER(wintypes.ULONG), ctypes.c_void_p, ctypes.c_char_p, wintypes.ULONG]
hid.HidP_GetUsages.restype = ctypes.c_long


def register(hwnd) -> bool:
    """Ask Windows to send this window every touchpad report, even in the background."""
    device = RAWINPUTDEVICE(PAGE_DIGITIZER, USAGE_TOUCHPAD, RIDEV_INPUTSINK, hwnd)
    return bool(w.user32.RegisterRawInputDevices(ctypes.byref(device), 1, ctypes.sizeof(RAWINPUTDEVICE)))


class _Device:
    """How to read one touchpad's reports."""

    def __init__(self, handle) -> None:
        size = wintypes.UINT(0)
        w.user32.GetRawInputDeviceInfoW(handle, RIDI_PREPARSEDDATA, None, ctypes.byref(size))
        self.preparsed = ctypes.create_string_buffer(size.value)
        w.user32.GetRawInputDeviceInfoW(handle, RIDI_PREPARSEDDATA, self.preparsed, ctypes.byref(size))
        caps = HIDP_CAPS()
        self.ok = hid.HidP_GetCaps(self.preparsed, ctypes.byref(caps)) == HIDP_STATUS_SUCCESS
        self.fingers: list[int] = []        # link collections that describe one finger each
        self.count_collection = 0
        self.x_max = self.y_max = 1
        if not self.ok or not caps.NumberInputValueCaps:
            self.ok = False
            return
        count = wintypes.USHORT(caps.NumberInputValueCaps)
        values = (HIDP_VALUE_CAPS * count.value)()
        if hid.HidP_GetValueCaps(HIDP_INPUT, values, ctypes.byref(count), self.preparsed) != HIDP_STATUS_SUCCESS:
            self.ok = False
            return
        for value in values[:count.value]:
            usage = value.UsageMin
            if value.UsagePage == PAGE_GENERIC and usage == USAGE_X:
                self.fingers.append(value.LinkCollection)
                self.x_max = max(1, value.LogicalMax)
            elif value.UsagePage == PAGE_GENERIC and usage == USAGE_Y:
                self.y_max = max(1, value.LogicalMax)
            elif value.UsagePage == PAGE_DIGITIZER and usage == USAGE_CONTACT_COUNT:
                self.count_collection = value.LinkCollection
        self.ok = bool(self.fingers)

    def _value(self, page: int, collection: int, usage: int, report: bytes) -> int | None:
        out = wintypes.ULONG(0)
        status = hid.HidP_GetUsageValue(HIDP_INPUT, page, collection, usage, ctypes.byref(out),
                                        self.preparsed, report, len(report))
        return out.value if status == HIDP_STATUS_SUCCESS else None

    def _touching(self, collection: int, report: bytes) -> bool:
        usages = (wintypes.USHORT * 8)()
        length = wintypes.ULONG(8)
        status = hid.HidP_GetUsages(HIDP_INPUT, PAGE_DIGITIZER, collection, usages, ctypes.byref(length),
                                    self.preparsed, report, len(report))
        return status == HIDP_STATUS_SUCCESS and USAGE_TIP in usages[:length.value]

    def read(self, report: bytes) -> tuple[int | None, list[tuple[int, float, float]]]:
        """(number of contacts announced by this report, touching fingers as (id, x, y) in 0..1)."""
        announced = self._value(PAGE_DIGITIZER, self.count_collection, USAGE_CONTACT_COUNT, report)
        fingers = []
        for collection in self.fingers:
            if not self._touching(collection, report):
                continue
            x = self._value(PAGE_GENERIC, collection, USAGE_X, report)
            y = self._value(PAGE_GENERIC, collection, USAGE_Y, report)
            contact = self._value(PAGE_DIGITIZER, collection, USAGE_CONTACT_ID, report)
            if x is not None and y is not None:
                fingers.append((contact if contact is not None else collection, x / self.x_max, y / self.y_max))
        return announced, fingers


class GestureTracker:
    """Turns successive finger positions into gestures. No Windows calls, so it can be tested."""

    def __init__(self) -> None:
        self.gesture: dict | None = None
        self.previous: dict[int, tuple[float, float]] = {}

    def update(self, t_ns: int, fingers: dict[int, tuple[float, float]]) -> list[tuple]:
        """Feed one complete frame of touching fingers. Returns finished gestures."""
        done = []
        if self.gesture and (len(fingers) != self.gesture["contacts"] or t_ns - self.gesture["last_ns"] > GESTURE_GAP_NS):
            done += self.finish()
        if len(fingers) >= 2:
            common = [c for c in fingers if c in self.previous]
            if self.gesture is None:
                self.gesture = {"contacts": len(fingers), "start_ns": t_ns, "last_ns": t_ns, "dx": 0.0, "dy": 0.0,
                                "travel": 0.0, "spread_start": _spread(fingers), "spread_end": _spread(fingers)}
            elif common:
                dx = sum(fingers[c][0] - self.previous[c][0] for c in common) / len(common)
                dy = sum(fingers[c][1] - self.previous[c][1] for c in common) / len(common)
                g = self.gesture
                g["dx"] += dx
                g["dy"] += dy
                g["travel"] += (dx * dx + dy * dy) ** 0.5
                g["spread_end"] = _spread(fingers)
                g["last_ns"] = t_ns
        self.previous = dict(fingers)
        return done

    def finish(self) -> list[tuple]:
        """Close the gesture in progress, if any."""
        g, self.gesture = self.gesture, None
        if g is None:
            return []
        change = g["spread_end"] - g["spread_start"]
        if g["contacts"] == 2 and abs(change) > 0.06 and abs(change) > g["travel"] * 0.6:
            kind = "pinch_out" if change > 0 else "pinch_in"
        elif g["travel"] < MIN_TRAVEL:
            kind = "tap"
        elif g["contacts"] == 2:
            kind = "scroll"
        else:
            kind = "swipe"
        return [("g", g["start_ns"], {
            "kind": kind, "contacts": g["contacts"], "dx": round(g["dx"], 4), "dy": round(g["dy"], 4),
            "spread_change": round(change, 4), "duration_ms": (g["last_ns"] - g["start_ns"]) // 1_000_000})]

    def idle(self, t_ns: int) -> list[tuple]:
        """Call regularly: a gesture ends when the fingers have been quiet for a moment."""
        if self.gesture and t_ns - self.gesture["last_ns"] > GESTURE_GAP_NS:
            self.previous = {}
            return self.finish()
        return []


def _spread(fingers: dict[int, tuple[float, float]]) -> float:
    xs, ys = [p[0] for p in fingers.values()], [p[1] for p in fingers.values()]
    cx, cy = sum(xs) / len(xs), sum(ys) / len(ys)
    return sum(((x - cx) ** 2 + (y - cy) ** 2) ** 0.5 for x, y in fingers.values()) / len(fingers)


class TouchpadReader:
    """Reads WM_INPUT messages and reports finished gestures."""

    def __init__(self) -> None:
        self.devices: dict = {}
        self.tracker = GestureTracker()
        self.frame: dict[int, tuple[float, float]] = {}
        self.expected = 0
        self.slots = 0
        self.reports = 0

    def handle(self, l_param, t_ns: int) -> list[tuple]:
        size = wintypes.UINT(0)
        header_size = ctypes.sizeof(RAWINPUTHEADER)
        w.user32.GetRawInputData(l_param, RID_INPUT, None, ctypes.byref(size), header_size)
        if not size.value:
            return []
        buffer = ctypes.create_string_buffer(size.value)
        if w.user32.GetRawInputData(l_param, RID_INPUT, buffer, ctypes.byref(size), header_size) != size.value:
            return []
        header = RAWINPUTHEADER.from_buffer(buffer)
        if header.dwType != RIM_TYPEHID:
            return []
        device = self.devices.get(header.hDevice)
        if device is None:
            device = self.devices[header.hDevice] = _Device(header.hDevice)
        if not device.ok:
            return []
        size_hid, count = (wintypes.DWORD * 2).from_buffer(buffer, header_size)
        data = buffer.raw[header_size + 8: header_size + 8 + size_hid * count]
        done = []
        for i in range(count):
            self.reports += 1
            announced, fingers = device.read(data[i * size_hid:(i + 1) * size_hid])
            # A touchpad may split one moment across several reports; the first says how
            # many finger slots the moment has, and it is complete once all were read.
            if announced:
                self.frame, self.expected, self.slots = {}, announced, 0
            self.slots += len(device.fingers)
            for contact, x, y in fingers:
                self.frame[contact] = (x, y)
            if self.slots >= self.expected:
                done += self.tracker.update(t_ns, self.frame)
                self.frame, self.expected, self.slots = {}, 0, 0
        return done

    def idle(self, t_ns: int) -> list[tuple]:
        return self.tracker.idle(t_ns)


def _watch(seconds: float = 20.0) -> None:
    """Print gestures as they happen. For checking a touchpad by hand."""
    import time

    module = w.kernel32.GetModuleHandleW(None)
    reader = TouchpadReader()
    seen: list = []

    def wndproc(hwnd, msg, w_param, l_param):
        if msg == WM_INPUT:
            seen.extend(reader.handle(l_param, time.perf_counter_ns()))
        return w.user32.DefWindowProcW(hwnd, msg, w_param, l_param)

    proc = w.WNDPROC(wndproc)
    cls = w.WNDCLASSW()
    cls.lpfnWndProc, cls.hInstance, cls.lpszClassName = proc, module, "AgenticRecorderTouchpadWatch"
    w.user32.RegisterClassW(ctypes.byref(cls))
    hwnd = w.user32.CreateWindowExW(0, cls.lpszClassName, "watch", 0, 0, 0, 0, 0, w.HWND_MESSAGE, None, module, None)
    print("registered:", register(hwnd))
    w.user32.SetTimer(None, 0, 50, None)
    msg = wintypes.MSG()
    end = time.monotonic() + seconds
    shown = 0
    while time.monotonic() < end and w.user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        w.user32.TranslateMessage(ctypes.byref(msg))
        w.user32.DispatchMessageW(ctypes.byref(msg))
        seen.extend(reader.idle(time.perf_counter_ns()))
        for gesture in seen[shown:]:
            print(gesture[2])
        shown = len(seen)
    print(f"reports {reader.reports}, touchpads {sum(1 for d in reader.devices.values() if d.ok)}, gestures {len(seen)}")


if __name__ == "__main__":
    import sys

    _watch(float(sys.argv[1]) if len(sys.argv) > 1 else 20.0)
