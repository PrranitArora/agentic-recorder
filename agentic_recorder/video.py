"""Continuous screen video, written as short MP4 segments.

Every frame passes the same privacy rules as a screenshot before it reaches the
encoder: nothing is captured while paused, locked or with a blocked application
in front; with the default "active_window" scope everything outside the window
in use is black; and blocked windows that overlap it are painted out.

Frames are only encoded when the picture changes, and each one carries the time
it was captured as its presentation timestamp, so a frame at `pts` microseconds
in a segment was captured at `start_mono_us + pts` on the same clock as the
input events.

To keep the cost down the capture rate follows the user: the full rate while
there is input, a slow rate while the screen changes on its own.
"""

from __future__ import annotations

import logging
import threading
import time
from fractions import Fraction
from pathlib import Path

import av

from .storage import atomic_write_json

log = logging.getLogger("agentic_recorder")
perf = time.perf_counter_ns
TIME_BASE = Fraction(1, 1_000_000)
MASK_REFRESH_NS = 250_000_000
# A page can change on screen slightly before its window title does. Frames wait this
# long before they are encoded, and are thrown away if a block or pause starts meanwhile.
HOLD_NS = 500_000_000
# How long after the last key or mouse event the full frame rate is kept.
ACTIVE_NS = 2_500_000_000


class VideoRecorder:
    def __init__(self, recorder) -> None:
        import numpy  # noqa: F401 - fail here, not in the capture loop, if it is missing

        self.rec = recorder
        self.cfg = recorder.config["video"]
        self.lock = threading.RLock()
        self.cameras: dict = {}
        self.outputs = recorder.platform.video_outputs()
        self.segment: dict | None = None
        self.segment_index: dict = {}
        self.last_raw: dict = {}
        self.canvas: dict = {}          # per display: a reusable frame, black outside the window
        self.canvas_rect: dict = {}
        self.last_sample: dict = {}     # per display: a thinned copy of the last frame kept
        self.pending: list = []
        self.dropped_for_privacy = 0
        self.mask_cache: tuple = (0, None, None)
        self.frames_total = 0
        self.frames_unchanged = 0
        self.segments_total = 0
        self.last_frame_ns = 0
        self.work_ms = 0.0
        self.error: str | None = None

    # ------------------------------------------------------------------ loop
    def run(self) -> None:
        fast = 1.0 / max(1, int(self.cfg["fps"]))
        slow = 1.0 / max(0.2, float(self.cfg.get("idle_fps", 2)))
        segment_ns = int(self.cfg["segment_s"] * 1e9)
        failures = 0
        while not self.rec.stop_event.wait(0):
            started = time.monotonic()
            try:
                self._step(segment_ns)
                failures = 0
            except Exception as exc:
                failures += 1
                self.error = repr(exc)[:200]
                log.warning("video capture failed: %r", exc)
                self.close_segment("error")
                self.cameras.clear()   # a display change invalidates the capture session
                self.canvas.clear()
                self.last_sample.clear()
                self.outputs = self.rec.platform.video_outputs()
                if failures >= 5:
                    self.rec.stop_event.wait(5.0)
            if self.rec.away:
                # Nobody is here and nothing is being captured: wait to be woken.
                self.rec.nap(slow, 2.0)
                continue
            active = perf() - self.rec.last_input_perf_ns < ACTIVE_NS
            interval = fast if active else slow
            # Sleep in short steps so the rate picks up at once when input resumes.
            while not self.rec.stop_event.is_set():
                remaining = interval - (time.monotonic() - started)
                if remaining <= 0:
                    break
                self.rec.stop_event.wait(min(remaining, fast))
                if not active and perf() - self.rec.last_input_perf_ns < ACTIVE_NS:
                    break
        self.close_segment("stop")

    def _step(self, segment_ns: int) -> None:
        rec = self.rec
        session = rec.session
        if not (session and rec.capturing() and rec.frames_enabled and rec.focus_hwnd and not rec.idle):
            # Keep the segment open across short interruptions; frames simply stop.
            if rec.capturing():
                self._flush(perf() - HOLD_NS)
            else:
                self.drop_pending()
            if self.segment and (session is None or session is not self.segment["session"]):
                self.close_segment("session_end")
            return
        monitor = rec.platform.monitor_for_window(rec.focus_hwnd)
        output = self._output_for(monitor)
        if output is None:
            return
        now = perf()
        segment = self.segment
        if segment and (segment["session"] is not session or segment["monitor"] != monitor["id"]
                        or now - segment["start_ns"] >= segment_ns):
            self.close_segment("rotate")
            segment = None

        t0 = perf()
        self._flush(t0 - HOLD_NS)
        raw = self._camera(output).grab()
        key = output["index"]
        if raw is None:
            if segment is not None or key not in self.last_raw:
                return                      # nothing changed on screen
            raw = self.last_raw[key]        # a new segment needs a first frame
            self.last_sample.pop(key, None)
        else:
            self.last_raw[key] = raw
        frame = self._apply_privacy(raw, monitor["bounds"], key, first=segment is None)
        if frame is None or not rec.capturing():
            return
        with self.lock:
            if self.segment is None:
                self._open_segment(session, monitor, raw.shape[1], raw.shape[0], t0)
            segment = self.segment
            picture = av.VideoFrame.from_ndarray(frame, format="bgra").reformat(
                segment["width"], segment["height"], "yuv420p", interpolation="AREA")
            self.pending.append((t0, picture))
        self.work_ms = self.work_ms * 0.9 + (perf() - t0) / 1e6 * 0.1

    # --------------------------------------------------------------- capture
    def _output_for(self, monitor: dict) -> dict | None:
        for output in self.outputs:
            if output["bounds"] == monitor["bounds"]:
                return output
        return None

    def _camera(self, output: dict):
        import dxcam

        camera = self.cameras.get(output["index"])
        if camera is None:
            camera = dxcam.create(device_idx=output["device"], output_idx=output["index"], output_color="BGRA")
            if camera is None:
                raise OSError("could not open the display for capture")
            self.cameras[output["index"]] = camera
        return camera

    def _apply_privacy(self, raw, bounds: list[int], key, first: bool):
        """Black out everything this frame must not show.

        Returns None to drop the frame: either it must not be shown, or the part
        that may be shown is the same as in the last frame kept.
        """
        import numpy as np

        rec = self.rec
        height, width = raw.shape[:2]
        scope = rec.config["capture"]["frame_scope"]
        if scope == "active_window":
            window = rec.window_field.get("bounds")
            if not window:
                return None
            x0, y0 = max(0, window[0] - bounds[0]), max(0, window[1] - bounds[1])
            x1, y1 = min(width, window[2] - bounds[0]), min(height, window[3] - bounds[1])
            if x1 - x0 < 16 or y1 - y0 < 16:
                return None
        else:
            x0, y0, x1, y1 = 0, 0, width, height
        # Reduce first. When the display is a whole multiple of the output size (a 4K
        # screen saved at 1920 wide), keep every f-th pixel: far cheaper than filtering
        # the full picture, and everything after this works on a quarter of the data.
        _, _, f = self._geometry(width, height)
        x0, y0, x1, y1 = (v // f * f for v in (x0, y0, x1, y1))
        part = np.ascontiguousarray(raw[y0:y1:f, x0:x1:f])
        rect = (x0 // f, y0 // f, x0 // f + part.shape[1], y0 // f + part.shape[0])

        # Has the visible part changed since the last frame kept?
        last = self.last_sample.get(key)
        if (not first and last is not None and last[0] == rect and last[1].shape == part.shape
                and np.array_equal(last[1], part)):
            self.frames_unchanged += 1
            return None
        self.last_sample[key] = (rect, part)

        # Reuse one frame per display: black everywhere, then the window copied in.
        shape = (height // f, width // f, raw.shape[2])
        canvas = self.canvas.get(key)
        if canvas is None or canvas.shape != shape:
            canvas = np.zeros(shape, dtype=raw.dtype)
            self.canvas[key] = canvas
            self.canvas_rect[key] = None
        old = self.canvas_rect.get(key)
        if old is not None and old != rect:
            canvas[old[1]:old[3], old[0]:old[2]] = 0
        canvas[rect[1]:rect[3], rect[0]:rect[2]] = part
        self.canvas_rect[key] = rect

        now = perf()
        stamp, cached_bounds, mask = self.mask_cache
        if now - stamp > MASK_REFRESH_NS or cached_bounds != bounds:
            count, coarse = rec.platform.blocked_mask(bounds, rec._is_blocked)
            mask = np.asarray(coarse) > 0 if count and coarse is not None else None
            self.mask_cache = (now, bounds, mask)
        if mask is not None:
            factor_y, factor_x = -(-shape[0] // mask.shape[0]), -(-shape[1] // mask.shape[1])
            full = np.repeat(np.repeat(mask, factor_y, axis=0), factor_x, axis=1)[:shape[0], :shape[1]]
            canvas[full] = 0
        return canvas

    def _geometry(self, src_w: int, src_h: int) -> tuple[int, int, int]:
        """Output width and height for a display, and the whole-number reduction used to get there."""
        max_width = int(self.cfg["max_width"])
        scale = min(1.0, max_width / src_w) if max_width else 1.0
        out_w, out_h = int(src_w * scale) // 2 * 2, int(src_h * scale) // 2 * 2
        f = src_w // out_w if out_w and src_w % out_w == 0 and src_h % (src_w // out_w) == 0 else 1
        return out_w, out_h, f

    # --------------------------------------------------------------- segments
    def _open_segment(self, session, monitor: dict, src_w: int, src_h: int, t_ns: int) -> None:
        out_w, out_h, _ = self._geometry(src_w, src_h)
        index = self.segment_index.get(session.session_id, 0)
        self.segment_index[session.session_id] = index + 1
        folder = session.dir / "video"
        folder.mkdir(exist_ok=True)
        name = f"seg-{index:04d}.mp4"
        container = av.open(str(folder / name), "w",
                            options={"movflags": "frag_keyframe+empty_moov+default_base_moof"})
        fps = int(self.cfg["fps"])
        stream = container.add_stream("libx264", rate=fps)
        stream.width, stream.height, stream.pix_fmt = out_w, out_h, "yuv420p"
        stream.codec_context.time_base = TIME_BASE
        stream.codec_context.gop_size = max(1, int(fps * float(self.cfg["keyframe_s"])))
        stream.options = {"preset": str(self.cfg["preset"]), "crf": str(self.cfg["crf"]), "tune": "zerolatency"}
        self.segment = {
            "session": session, "index": index, "file": f"video/{name}", "path": folder / name,
            "container": container, "stream": stream, "start_ns": t_ns,
            "start_mono_us": session.mono_us(t_ns), "last_pts": -1, "monitor": monitor["id"],
            "bounds": monitor["bounds"], "width": out_w, "height": out_h,
            "scale": round(out_w / src_w, 4), "fps": fps, "frame_ts": [],
        }

    def drop_pending(self) -> None:
        """Discard frames that were captured but not yet encoded."""
        with self.lock:
            self.dropped_for_privacy += len(self.pending)
            self.pending.clear()

    def _flush(self, up_to_ns: int) -> None:
        """Encode held-back frames captured at or before `up_to_ns`."""
        with self.lock:
            while self.pending and self.pending[0][0] <= up_to_ns:
                t_ns, picture = self.pending.pop(0)
                if self.segment is not None:
                    self._encode(picture, t_ns)

    def _encode(self, picture, t_ns: int) -> None:
        segment = self.segment
        if not segment["frame_ts"]:
            # Announce the segment only once it really holds a frame.
            self.segments_total += 1
            self.rec.emit("video_segment", {
                "action": "start", "file": segment["file"], "monitor": segment["monitor"],
                "bounds": segment["bounds"], "width": segment["width"], "height": segment["height"],
                "scale": segment["scale"], "fps": segment["fps"], "codec": "h264",
                "scope": self.rec.config["capture"]["frame_scope"],
            }, segment["start_ns"])
        pts = max((t_ns - segment["start_ns"]) // 1000, segment["last_pts"] + 1)
        picture.pts, picture.time_base = pts, TIME_BASE
        for packet in segment["stream"].encode(picture):
            segment["container"].mux(packet)
        segment["last_pts"] = pts
        segment["frame_ts"].append(segment["start_mono_us"] + pts)
        self.frames_total += 1
        self.last_frame_ns = t_ns

    def close_segment(self, reason: str) -> dict | None:
        """Finish the open segment and write its index. Safe to call from any thread."""
        with self.lock:
            if self.segment is not None:
                if self.rec.capturing():
                    self._flush(perf())
                else:
                    self.drop_pending()
            self.pending.clear()
            segment, self.segment = self.segment, None
            if segment is None:
                return None
            try:
                for packet in segment["stream"].encode(None):
                    segment["container"].mux(packet)
                segment["container"].close()
            except Exception as exc:
                log.warning("closing video segment failed: %r", exc)
            frames = segment["frame_ts"]
            if not frames:
                # Every frame was withheld (for example a block began at once): leave no trace.
                try:
                    segment["path"].unlink(missing_ok=True)
                except OSError:
                    pass
                session_id = segment["session"].session_id
                if self.segment_index.get(session_id) == segment["index"] + 1:
                    self.segment_index[session_id] = segment["index"]
                return None
            info = {
                "file": segment["file"], "start_mono_us": segment["start_mono_us"], "end_mono_us": frames[-1],
                "monitor": segment["monitor"], "bounds": segment["bounds"], "width": segment["width"],
                "height": segment["height"], "scale": segment["scale"], "frames": len(frames),
                "frame_ts_mono_us": frames, "end_reason": reason,
            }
            try:
                atomic_write_json(Path(str(segment["path"])[:-4] + ".json"), info)
            except OSError:
                log.exception("could not write the video segment index")
            if self.rec.session is segment["session"]:
                self.rec.emit("video_segment", {"action": "end", "file": segment["file"], "frames": len(frames),
                                                "end_mono_us": frames[-1], "reason": reason})
            return info

    def delete_since(self, session, cutoff_mono_us: int) -> int:
        """Delete every segment of `session` that contains video at or after the cutoff."""
        import json

        self.close_segment("deleted")
        removed = 0
        for index_path in (session.dir / "video").glob("seg-*.json"):
            try:
                info = json.loads(index_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if info.get("end_mono_us", 0) >= cutoff_mono_us:
                for path in (index_path, index_path.with_suffix(".mp4")):
                    try:
                        path.unlink()
                    except OSError:
                        pass
                removed += 1
        return removed

    def status(self) -> dict:
        segment = self.segment
        return {
            "enabled": True, "frames": self.frames_total, "segments": self.segments_total,
            "frames_skipped_unchanged": self.frames_unchanged,
            "current": segment["file"] if segment else None,
            "last_frame_age_s": round((perf() - self.last_frame_ns) / 1e9, 1) if self.last_frame_ns else None,
            "work_ms_per_frame": round(self.work_ms, 1), "error": self.error,
            "frames_discarded_for_privacy": self.dropped_for_privacy,
        }
