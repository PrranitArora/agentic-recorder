"""Self-test: inject known input and measure how much of it the recorder captured.

Safe mode (default) presses F24, a key no application uses, and nudges the
pointer by one pixel and back. Full mode also opens a small test window and
clicks and types inside it, which checks click coordinates, screenshots,
element lookup and character masking.

Injected events are flagged `"source": "injected"`, so they never mix with the
user's own input.
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from .storage import precise_wall_ns
from .verify import list_sessions, read_jsonl

VK_F24 = 0x87
MOVE_COUNT = 20


def _wall_us(ts_utc: str) -> int:
    return int(datetime.fromisoformat(ts_utc.replace("Z", "+00:00")).timestamp() * 1e6)


def _collect(root: Path, since_us: int) -> tuple[list[dict], list[dict]]:
    """Injected events and mouse moves recorded since `since_us` (wall clock)."""
    events, moves = [], []
    for manifest in list_sessions(root):
        if _wall_us(manifest.get("end_utc") or manifest["start_utc"]) < since_us - 2_000_000 and not manifest.get("open"):
            continue
        session_dir = Path(manifest["path"])
        for part in sorted(session_dir.glob("events-*.jsonl")):
            events.extend(e for _, e in read_jsonl(part) if e and _wall_us(e["ts_utc"]) >= since_us)
        for part in sorted(session_dir.glob("mouse-*.jsonl")):
            moves.extend(m for _, m in read_jsonl(part)
                         if m and m.get("source") == "injected" and _wall_us(m["ts_utc"]) >= since_us)
    return events, moves


def _timing(sent_us: list[int], captured: list[dict]) -> dict:
    errors = [(_wall_us(e["ts_utc"]) - s) / 1000.0 for s, e in zip(sent_us, captured)]
    if not errors:
        return {}
    errors.sort()
    return {"median_ms": round(errors[len(errors) // 2], 2), "max_ms": round(errors[-1], 2),
            "min_ms": round(errors[0], 2)}


def _video_alignment(root: Path, downs: list[dict], point: tuple[int, int]) -> dict:
    """Compare when each click happened with when the video shows its effect.

    The test window flips a patch between black and white on every click. For each
    click this finds the first video frame showing the new colour; the lag between
    the click's timestamp and that frame's timestamp should be between zero and a
    few frame intervals. A negative lag would mean video and events are misaligned.
    """
    import av

    if not downs:
        return {"passed": False, "reason": "no clicks were captured"}
    session_dir = None
    for manifest in list_sessions(root):
        if manifest["session_id"] == downs[0]["session_id"]:
            session_dir = Path(manifest["path"])
    samples: list[tuple[int, bool]] = []   # (frame time, patch is dark)
    for index_path in sorted((session_dir / "video").glob("seg-*.json")) if session_dir else []:
        index = json.loads(index_path.read_text(encoding="utf-8"))
        stamps, bounds, scale = index["frame_ts_mono_us"], index["bounds"], index["scale"]
        if not stamps or stamps[-1] < downs[0]["ts_mono_us"] - 2_000_000:
            continue
        x, y = int((point[0] - bounds[0]) * scale), int((point[1] - bounds[1]) * scale)
        with av.open(str(index_path.with_suffix(".mp4"))) as container:
            for stamp, frame in zip(stamps, container.decode(video=0)):
                if 0 <= x < frame.width and 0 <= y < frame.height:
                    luma = frame.to_ndarray(format="gray")[max(0, y - 2): y + 3, max(0, x - 2): x + 3].mean()
                    samples.append((stamp, luma < 128))
    if not samples:
        return {"passed": False, "reason": "no video frames cover the test window"}
    lags = []
    for number, click in enumerate(downs, 1):
        dark_after = number % 2 == 1
        shown = next((stamp for stamp, dark in samples
                      if stamp >= click["ts_mono_us"] - 400_000 and dark == dark_after
                      and stamp > (lags[-1][1] if lags else 0)), None)
        if shown is not None:
            lags.append(((shown - click["ts_mono_us"]) / 1000.0, shown))
    values = sorted(lag for lag, _ in lags)
    if len(values) < len(downs):
        return {"passed": False, "clicks": len(downs), "matched": len(values),
                "reason": "some clicks have no video frame showing their effect"}
    result = {"clicks": len(downs), "matched": len(values), "frames_examined": len(samples),
              "lag_ms_min": round(values[0], 1), "lag_ms_median": round(values[len(values) // 2], 1),
              "lag_ms_max": round(values[-1], 1),
              "note": "lag = time from the click to the first video frame showing its effect"}
    result["passed"] = values[0] >= -30 and values[-1] <= 400
    return result


def run_selftest(root: Path, info: dict, safe: bool = True, count: int = 50) -> int:
    if sys.platform != "win32":
        print("The self-test is only implemented on Windows.")
        return 1
    from .cli import _api
    from .platform_windows import inject, winapi

    winapi.set_dpi_aware()
    status = _api(info, "/api/status")
    if status["state"] in ("paused", "locked"):
        print(f"The recorder is {status['state']}; resume it before running the self-test.")
        return 1
    if safe and status["state"] == "blocked":
        print("A blocked application is in front, so input is not being recorded. "
              "Switch to another window, or run with --full.")
        return 1

    results: dict = {"mode": "safe" if safe else "full", "started_utc": datetime.now(timezone.utc).isoformat()}
    start_us = precise_wall_ns() // 1000
    sent_keys_us: list[int] = []
    window = None
    targets: list[tuple[int, int]] = []
    received = {"clicks": 0, "keys": 0}
    patch: dict = {}
    typed = "selftest"

    if not safe:
        import tkinter as tk

        window = tk.Tk()
        window.title("Agentic Recorder self-test")
        window.attributes("-topmost", True)
        width, height = 480, 320
        window.geometry(f"{width}x{height}+200+200")
        canvas = tk.Canvas(window, width=width, height=height, bg="#f4f4f4", highlightthickness=0)
        canvas.pack(fill="both", expand=True)
        canvas.create_text(width // 2, 22, text="Self-test in progress. Please do not touch the mouse.",
                           fill="#333333")
        def on_click(_event):
            # Each click flips a patch between black and white, so the video shows
            # exactly when the click took effect.
            received["clicks"] += 1
            canvas.itemconfigure(patch["id"], fill="#000000" if received["clicks"] % 2 else "#ffffff")
            canvas.update_idletasks()

        canvas.bind("<Button-1>", on_click)
        window.bind("<Key>", lambda _e: received.__setitem__("keys", received["keys"] + 1))
        window.update()
        window.focus_force()
        window.update()
        time.sleep(0.4)
        window.update()
        ox, oy = canvas.winfo_rootx(), canvas.winfo_rooty()
        cw, ch = canvas.winfo_width(), canvas.winfo_height()
        for row in range(3):
            for col in range(3):
                tx, ty = ox + int(cw * (col + 1) / 4), oy + int(ch * (row + 1.3) / 4.6)
                targets.append((tx, ty))
                canvas.create_oval(tx - ox - 6, ty - oy - 6, tx - ox + 6, ty - oy + 6, outline="#888888")
        patch["id"] = canvas.create_rectangle(16, ch - 56, 136, ch - 12, fill="#ffffff", outline="#888888")
        patch["point"] = (ox + 76, oy + ch - 34)
        window.update()

    def wait(seconds: float) -> None:
        """Sleep while keeping the test window responsive, as a real application is."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if window is not None:
                window.update()
            time.sleep(0.004)

    origin = inject.cursor_pos()
    sent_clicks_us: list[int] = []
    typed_received = 0
    try:
        if window is not None:
            for tx, ty in targets:
                inject.mouse_move(tx, ty)
                wait(0.05)
                sent_clicks_us.append(precise_wall_ns() // 1000)
                inject.mouse_button(tx, ty, True)
                wait(0.03)
                inject.mouse_button(tx, ty, False)
                wait(0.25)
            for ch_ in typed:
                vk = ord(ch_.upper())
                inject.key(vk, True)
                wait(0.015)
                inject.key(vk, False)
                wait(0.03)
            typed_received = received["keys"]

        for _ in range(count):
            sent_keys_us.append(precise_wall_ns() // 1000)
            inject.key(VK_F24, True)
            time.sleep(0.008)
            inject.key(VK_F24, False)
            time.sleep(0.008)

        x, y = inject.cursor_pos()
        for i in range(MOVE_COUNT):
            inject.mouse_move(x + (1 if i % 2 == 0 else 0), y)
            time.sleep(0.045)
    finally:
        inject.set_cursor(*origin)
        if window is not None:
            wait(0.9)  # let the after-click screenshots happen while the window is visible
            window.destroy()
            window = None

    time.sleep(1.6)  # the recorder flushes to disk twice a second
    if not safe and status.get("video", {}).get("enabled"):
        try:
            _api(info, "/api/control", {"action": "rotate_video"})   # finish the segment so it can be read
        except Exception:
            pass
    events, moves = _collect(root, start_us - 500_000)
    injected = [e for e in events if e.get("source") == "injected"]

    f24_down = [e for e in injected if e["type"] == "key_down" and e["data"].get("vk") == VK_F24]
    f24_up = [e for e in injected if e["type"] == "key_up" and e["data"].get("vk") == VK_F24]
    results["keys"] = {
        "sent": count, "captured_down": len(f24_down), "captured_up": len(f24_up),
        "recall": round(min(len(f24_down), len(f24_up)) / count, 4) if count else None,
        "timing": _timing(sent_keys_us, f24_down),
    }
    results["mouse_moves"] = {"sent": MOVE_COUNT, "captured": len(moves),
                              "note": "movement is sampled, so capturing fewer than sent is expected"}
    ok = results["keys"]["recall"] == 1.0

    if not safe:
        downs = [e for e in injected if e["type"] == "mouse_down"]
        ups = [e for e in injected if e["type"] == "mouse_up"]
        exact = sum(1 for e, t in zip(downs, targets) if (e["data"]["x"], e["data"]["y"]) == t)
        off = [(e["data"]["x"] - t[0], e["data"]["y"] - t[1]) for e, t in zip(downs, targets)
               if (e["data"]["x"], e["data"]["y"]) != t]
        by_ref_frame = {e["data"].get("ref"): e for e in events
                        if e["type"] == "frame" and e["data"].get("trigger") == "click"}
        by_ref_element = {e["data"].get("ref"): e for e in events if e["type"] == "element"}
        frame_lag = [(by_ref_frame[d["event_id"]]["ts_mono_us"] - d["ts_mono_us"]) / 1000.0
                     for d in downs if d["event_id"] in by_ref_frame]
        elements_ok = sum(1 for d in downs
                          if by_ref_element.get(d["event_id"], {}).get("data", {}).get("status") == "ok")
        results["clicks"] = {
            "sent": len(targets), "received_by_test_window": received["clicks"],
            "captured_down": len(downs), "captured_up": len(ups),
            "exact_position": exact, "position_errors_px": off[:5],
            "with_screenshot": len(frame_lag),
            "screenshot_lag_ms_max": round(max(frame_lag), 1) if frame_lag else None,
            "with_element": elements_ok,
            "timing": _timing(sent_clicks_us, downs),
        }
        chars = [e for e in injected if e["type"] == "key_down" and e["data"].get("key") == "char"]
        leaked = [e for e in injected if e["type"] in ("key_down", "key_up")
                  and e["data"].get("vk") not in (None, VK_F24)]
        results["typed_text"] = {
            "sent": len(typed), "received_by_test_window": typed_received,
            "captured_as_masked_char": len(chars), "captured_with_key_identity": len(leaked),
            "text_capture_setting": "see config.json capture.text",
        }
        ok = ok and len(downs) == len(targets) == len(ups) and exact == len(targets)
        if status.get("video", {}).get("enabled"):
            results["video_alignment"] = _video_alignment(root, downs, patch["point"])
            ok = ok and results["video_alignment"].get("passed", False)

    results["passed"] = bool(ok)
    out = root / "health" / f"selftest-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.json"
    out.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(json.dumps(results, indent=2))
    print(f"\nSelf-test {'PASSED' if ok else 'FAILED'}. Report saved to {out}")
    return 0 if ok else 2
