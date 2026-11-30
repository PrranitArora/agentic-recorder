"""Input sensor: runs in its own process so the hooks are never delayed.

Windows calls the low-level hook callbacks on this process's single thread for
every key and mouse event on the system, and silently removes a hook whose
callback is slow. So this process does nothing else: callbacks append a small
tuple to a list, and a timer on the same thread sends the list to the recorder
every few milliseconds.

Tuples sent to the recorder (first item is the kind, second the time in ns):
  ("k", t, down, vk, scan, flags)             key
  ("m", t, msg, x, y, mouse_data, flags)       mouse button, wheel or sampled move
  ("w", t, reason, window_dict)                foreground window changed or renamed
  ("f", t, hwnd)                               keyboard focus moved inside a window
  ("c", t, seq, formats)                       clipboard content changed
  ("g", t, gesture_dict)                       touchpad gesture with two or more fingers
  ("r", t, action, detail)                     sensor status (hooks reinstalled, ...)
  ("s", t, stats_dict)                         once a second: counts and timings
"""

from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

from . import touchpad
from . import winapi as w

FLUSH_MS = 12
SLOW_FLUSH_MS = 250            # how often this process wakes when there has been no input for a while
SLOW_AFTER_NS = 10_000_000_000
FOCUS_MIN_INTERVAL_NS = 100_000_000
HOOK_GAP_NS = 4_000_000_000


def run(conn, mouse_move_hz: int, want_clipboard: bool, want_touchpad: bool = True) -> None:
    """Entry point of the sensor process. `conn` is a multiprocessing pipe end."""
    import sys

    sys.setswitchinterval(0.0005)
    w.set_dpi_aware()
    now = time.perf_counter_ns
    out: list = []
    move_interval = int(1e9 / max(1, mouse_move_hz))
    state = {
        "last_move": 0, "pending_move": None, "last_focus": 0,
        "n_key": 0, "n_mouse": 0, "n_move_raw": 0, "max_cb_ns": 0,
        "last_hook_ns": now(), "last_hook_tick": w.kernel32.GetTickCount(),
        "fg": 0, "fg_title": "", "last_reinstall": 0, "clip_seq": 0,
    }

    state.update({"fast": True, "timer": 0, "thread": w.kernel32.GetCurrentThreadId()})

    def speed_up() -> None:
        """Input has resumed: wake often again, and deliver what was just captured straight away."""
        state["fast"] = True
        w.user32.SetTimer(None, state["timer"], FLUSH_MS, None)
        w.user32.PostThreadMessageW(state["thread"], w.WM_TIMER, 0, 0)

    def slow_down() -> None:
        """No input for a while: wake a few times a second instead of eighty."""
        state["fast"] = False
        w.user32.SetTimer(None, state["timer"], SLOW_FLUSH_MS, None)

    def keyboard_proc(n_code, w_param, l_param):
        if n_code == 0:
            t0 = now()
            k = l_param.contents
            out.append(("k", t0, w_param in (w.WM_KEYDOWN, w.WM_SYSKEYDOWN), k.vkCode, k.scanCode, k.flags))
            state["n_key"] += 1
            state["last_hook_ns"] = t0
            if not state["fast"]:
                speed_up()
            state["last_hook_tick"] = k.time
            dt = now() - t0
            if dt > state["max_cb_ns"]:
                state["max_cb_ns"] = dt
        return w.user32.CallNextHookEx(None, n_code, w_param, ctypes.cast(l_param, ctypes.c_void_p))

    def mouse_proc(n_code, w_param, l_param):
        if n_code == 0:
            t0 = now()
            m = l_param.contents
            item = ("m", t0, w_param, m.pt.x, m.pt.y, m.mouseData, m.flags)
            if w_param == w.WM_MOUSEMOVE:
                state["n_move_raw"] += 1
                if t0 - state["last_move"] >= move_interval:
                    out.append(item)
                    state["last_move"] = t0
                    state["pending_move"] = None
                else:
                    state["pending_move"] = item
            else:
                # Emit the latest position first so the path ends where the click lands.
                if state["pending_move"] is not None:
                    out.append(state["pending_move"])
                    state["pending_move"] = None
                    state["last_move"] = t0
                out.append(item)
                state["n_mouse"] += 1
            state["last_hook_ns"] = t0
            if not state["fast"]:
                speed_up()
            state["last_hook_tick"] = m.time
            dt = now() - t0
            if dt > state["max_cb_ns"]:
                state["max_cb_ns"] = dt
        return w.user32.CallNextHookEx(None, n_code, w_param, ctypes.cast(l_param, ctypes.c_void_p))

    def report_foreground(reason: str, hwnd) -> None:
        info = w.describe_window(hwnd)
        state["fg"] = info["hwnd"]
        state["fg_title"] = info["title"]
        out.append(("w", now(), reason, info))

    def winevent_proc(_hook, event, hwnd, id_object, _id_child, _thread, _time):
        try:
            if event in (w.EVENT_SYSTEM_FOREGROUND, w.EVENT_SYSTEM_MINIMIZEEND):
                fg = w.user32.GetForegroundWindow()
                if fg and int(fg) != state["fg"]:
                    report_foreground("foreground", fg)
            elif event == w.EVENT_OBJECT_NAMECHANGE:
                if id_object == w.OBJID_WINDOW and hwnd and int(hwnd) == state["fg"]:
                    if w.window_text(hwnd) != state["fg_title"]:
                        report_foreground("title", hwnd)
            elif event == w.EVENT_OBJECT_FOCUS:
                t = now()
                if t - state["last_focus"] >= FOCUS_MIN_INTERVAL_NS:
                    state["last_focus"] = t
                    out.append(("f", t, int(hwnd) if hwnd else 0))
        except Exception as exc:  # never let an exception escape into the OS callback
            out.append(("r", now(), "sensor_error", repr(exc)[:200]))

    kb_cb = w.KEYBOARD_HOOKPROC(keyboard_proc)
    ms_cb = w.MOUSE_HOOKPROC(mouse_proc)
    we_cb = w.WINEVENTPROC(winevent_proc)
    hooks: dict = {"kb": None, "ms": None}
    module = w.kernel32.GetModuleHandleW(None)

    def install_hooks() -> bool:
        for key in ("kb", "ms"):
            if hooks[key]:
                w.user32.UnhookWindowsHookEx(hooks[key])
        hooks["kb"] = w.user32.SetWindowsHookExW(w.WH_KEYBOARD_LL, kb_cb, module, 0)
        hooks["ms"] = w.user32.SetWindowsHookExW(w.WH_MOUSE_LL, ms_cb, module, 0)
        return bool(hooks["kb"] and hooks["ms"])

    ok = install_hooks()
    flags = w.WINEVENT_OUTOFCONTEXT | w.WINEVENT_SKIPOWNPROCESS
    win_hooks = [
        w.user32.SetWinEventHook(w.EVENT_SYSTEM_FOREGROUND, w.EVENT_SYSTEM_FOREGROUND, None, we_cb, 0, 0, flags),
        w.user32.SetWinEventHook(w.EVENT_SYSTEM_MINIMIZEEND, w.EVENT_SYSTEM_MINIMIZEEND, None, we_cb, 0, 0, flags),
        w.user32.SetWinEventHook(w.EVENT_OBJECT_FOCUS, w.EVENT_OBJECT_FOCUS, None, we_cb, 0, 0, flags),
        w.user32.SetWinEventHook(w.EVENT_OBJECT_NAMECHANGE, w.EVENT_OBJECT_NAMECHANGE, None, we_cb, 0, 0, flags),
    ]

    # A message-only window receives clipboard changes and raw touchpad reports.
    touchpad_reader = None
    touchpad_ok = False

    def wndproc(hwnd, msg, w_param, l_param):
        try:
            if msg == w.WM_CLIPBOARDUPDATE:
                seq = w.user32.GetClipboardSequenceNumber()
                if seq != state["clip_seq"]:
                    state["clip_seq"] = seq
                    formats = [name for name, fmt in (("text", 13), ("image", 2), ("files", 15))
                               if w.user32.IsClipboardFormatAvailable(fmt)]
                    out.append(("c", now(), seq, formats))
                return 0
            if msg == touchpad.WM_INPUT and touchpad_reader is not None:
                out.extend(touchpad_reader.handle(l_param, now()))
                # The touchpad was read, so this input is not "unseen".
                state["last_hook_tick"] = w.kernel32.GetTickCount()
                state["last_hook_ns"] = now()
                if not state["fast"]:
                    speed_up()
        except Exception as exc:
            out.append(("r", now(), "sensor_error", repr(exc)[:200]))
        return w.user32.DefWindowProcW(hwnd, msg, w_param, l_param)

    wndproc_ref = w.WNDPROC(wndproc)
    cls = w.WNDCLASSW()
    cls.lpfnWndProc = wndproc_ref
    cls.hInstance = module
    cls.lpszClassName = "AgenticRecorderSensor"
    clip_hwnd = None
    if w.user32.RegisterClassW(ctypes.byref(cls)):
        clip_hwnd = w.user32.CreateWindowExW(
            0, cls.lpszClassName, "sensor", 0, 0, 0, 0, 0, w.HWND_MESSAGE, None, module, None)
        if clip_hwnd and want_clipboard:
            w.user32.AddClipboardFormatListener(clip_hwnd)
        if clip_hwnd and want_touchpad:
            touchpad_reader = touchpad.TouchpadReader()
            touchpad_ok = touchpad.register(clip_hwnd)

    out.append(("r", now(), "sensor_started", {
        "hooks_ok": ok, "win_hooks": sum(1 for h in win_hooks if h),
        "clipboard": bool(clip_hwnd and want_clipboard), "touchpad": touchpad_ok, "perf_ns": now(), "wall_ns": time.time_ns(),
    }))
    report_foreground("initial", w.user32.GetForegroundWindow())

    state["timer"] = w.user32.SetTimer(None, 0, FLUSH_MS, None)
    msg = wintypes.MSG()
    last_stats = now()
    last_fg_poll = now()
    running = True

    while running and w.user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        if msg.message != w.WM_TIMER or msg.hWnd:
            w.user32.TranslateMessage(ctypes.byref(msg))
            w.user32.DispatchMessageW(ctypes.byref(msg))
            continue

        t = now()
        if state["fast"] and t - state["last_hook_ns"] > SLOW_AFTER_NS:
            slow_down()
        if touchpad_reader is not None:
            out.extend(touchpad_reader.idle(t))
        pending = state["pending_move"]
        if pending is not None and t - state["last_move"] >= move_interval:
            out.append(pending)
            state["pending_move"] = None
            state["last_move"] = t

        # Fallback in case a foreground or title change produced no event.
        if t - last_fg_poll >= (500_000_000 if state["fast"] else 2_000_000_000):
            last_fg_poll = t
            fg = w.user32.GetForegroundWindow()
            if fg and int(fg) != state["fg"]:
                report_foreground("foreground_poll", fg)
            elif fg and w.window_text(fg) != state["fg_title"]:
                report_foreground("title_poll", fg)

            # The system saw input that the hooks did not. Either the hooks are gone
            # (Windows removes slow hooks silently), an elevated window has focus, or the
            # input is a kind hooks never see, such as touchpad gestures that an
            # application reads directly. Reinstall the hooks in case, and report it.
            behind_ms = (w.last_input_tick() - state["last_hook_tick"]) & 0xFFFFFFFF
            if 4000 < behind_ms < 0x7FFFFFFF and t - state["last_reinstall"] > HOOK_GAP_NS:
                state["last_reinstall"] = t
                ok = install_hooks()
                state["last_hook_tick"] = w.last_input_tick()
                out.append(("r", t, "unseen_input", {"hooks_ok": ok, "unseen_input_ms": behind_ms}))

        if t - last_stats >= (1_000_000_000 if state["fast"] else 3_000_000_000):
            last_stats = t
            out.append(("s", t, {
                "keys": state["n_key"], "mouse": state["n_mouse"],
                "moves_raw": state["n_move_raw"], "max_cb_us": state["max_cb_ns"] // 1000,
                "slow_polling": not state["fast"],
            }))
            state["n_key"] = state["n_mouse"] = state["n_move_raw"] = state["max_cb_ns"] = 0

        try:
            if out:
                batch = out[:]
                del out[:len(batch)]
                conn.send(batch)
            while conn.poll():
                if conn.recv() == "stop":
                    running = False
        except (EOFError, OSError, BrokenPipeError):
            running = False  # the recorder is gone

    for key in ("kb", "ms"):
        if hooks[key]:
            w.user32.UnhookWindowsHookEx(hooks[key])
    for hook in win_hooks:
        if hook:
            w.user32.UnhookWinEvent(hook)
