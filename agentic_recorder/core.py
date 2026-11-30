"""The recorder: turns sensor input into timestamped events on disk.

Threads in this process:
  ingest    reads batches from the sensor process, applies privacy rules, writes events
  frames    takes screenshots on clicks, focus changes and a timer
  elements  looks up the interface element under a click or in focus
  system    idle, lock, sleep, storage limits, heartbeat, file flushing

`seq` is the order events were written. `ts_mono_us` is when the thing happened.
Input events are written in time order. Frames and elements are written when
their work finishes, so they can carry an earlier time than their neighbours.
"""

from __future__ import annotations

import json
import logging
import multiprocessing as mp
import os
import queue
import subprocess
import threading
import time
import zlib
from collections import Counter
from pathlib import Path

from . import SCHEMA_VERSION, __version__, keys
from .config import load_config, load_device
from .paths import cloud_sync_warning, ensure_layout
from .prompt import TITLE as PROMPT_TITLE
from .redact import redact
from .host import get_platform
from .launch import self_command
from .storage import (Session, atomic_write_json, close_stale_sessions, disk_free, folder_size,
                      precise_wall_ns, prune_uploaded, utc_iso, uuid7)

log = logging.getLogger("agentic_recorder")
perf = time.perf_counter_ns

MOUSE_BUTTONS = {
    0x0201: ("mouse_down", "left"), 0x0202: ("mouse_up", "left"),
    0x0204: ("mouse_down", "right"), 0x0205: ("mouse_up", "right"),
    0x0207: ("mouse_down", "middle"), 0x0208: ("mouse_up", "middle"),
    0x020B: ("mouse_down", "x"), 0x020C: ("mouse_up", "x"),
}
WM_MOUSEMOVE, WM_MOUSEWHEEL, WM_MOUSEHWHEEL = 0x0200, 0x020A, 0x020E
TITLE_MIN_INTERVAL_NS = 2_000_000_000
TEXT_PAUSE_NS = 3_000_000_000
TEXT_MAX_CHARS = 500
SITE_REASONS = ("blocked_site", "site_not_allowed", "site_unknown")
STALE_REQUEST_NS = 1_200_000_000


class Recorder:
    def __init__(self, root: Path) -> None:
        self.root = root
        ensure_layout(root)
        self.config = load_config(root)
        self.platform = get_platform()
        self.platform.set_dpi_aware()
        self.device = load_device(root, self.platform.device_profile())
        self.lock = threading.RLock()
        self.stop_event = threading.Event()   # set once shutdown has begun
        self.quit_event = threading.Event()   # set to ask the main loop to shut down
        self.session: Session | None = None
        self.started_wall_ns = precise_wall_ns()

        # What is in front right now. These dicts go on every event as-is.
        self.app_field: dict = {"name": None, "exe": None, "pid": None}
        self.window_field: dict = {"id": None, "title": None, "class": None, "bounds": None}
        self.display_field: dict = {"id": None, "width": None, "height": None, "scale": None, "origin": None}
        self.focus_hwnd = 0
        self.focus_since_ns = perf()
        self.last_title_emit_ns = 0
        self.title_key = ""

        self.paused = False
        self.locked = False
        self.away = False                       # idle or locked: nothing to capture, so polls slow down
        self.wake = threading.Event()           # set while the user is here; sleeping loops wait on it
        self.wake.set()
        self.idle_started_mono = time.monotonic()
        self.idle = False
        self.blocked_reason: str | None = None
        self.secure_field = False
        self.mods: set[str] = set()
        self.keys_down: dict[int, bool] = {}   # key code -> was its press masked?
        self.swallow_vks: set[int] = set()

        self.totals: Counter = Counter()
        self.window: Counter = Counter()
        self.dropped: Counter = Counter()
        self.last_event_wall_ns = 0
        self.last_input_perf_ns = 0

        self.sensor_proc: mp.Process | None = None
        self.sensor_conn = None
        self.sensor_offset_ns = 0
        self.sensor_stats: dict = {}
        self.sensor_last_seen_ns = perf()
        self.sensor_restarts = 0
        self.hooks_ok = False

        self.frame_requests: list[tuple] = []
        self.frame_lock = threading.Lock()
        self.frames_enabled = True
        self.frames_reason: str | None = None
        self.frames_saved = 0
        self.frames_skipped = 0
        self.video = None
        self.uploader = None
        self.last_domain: str | None = None
        self.recent_frames: list[tuple] = []   # (capture time, file name, path) of the last screenshots
        self.video_error: str | None = None
        self.element_requests: queue.Queue = queue.Queue()
        self.elements_available = False
        self.elements_error: str | None = None

        privacy = self.config["privacy"]
        self._blocked_apps = {a.lower() for a in privacy["blocked_apps"]}
        self._blocked_titles = [p.lower() for p in privacy["blocked_title_patterns"]]
        self._allowlist = privacy.get("mode") == "allowlist"
        self._allowed_apps = {a.lower() for a in privacy.get("allowed_apps", [])}
        self._allowed_sites = [s.lower() for s in privacy.get("allowed_sites", [])]
        self._blocked_sites = [s.lower() for s in privacy.get("blocked_sites", [])]
        capture = self.config["capture"]
        self._text_apps = {a.lower() for a in capture.get("text_apps", [])}
        self._text_sites = [s.lower() for s in capture.get("text_sites", [])]
        self.last_prompt_mono = time.monotonic()    # the first prompt comes one interval after starting
        self.prompt_running = False
        self.prompts_asked = 0
        self.text_buffer: list[str] = []            # characters typed in the current field
        self.text_meta: dict = {}
        self.site_blocks: dict[int, str] = {}        # browser window -> why its current site is not recorded
        self.pending_title: tuple | None = None      # a browser title held back until its site is known
        self.server_port: int | None = None
        self.server_token: str | None = None
        self.threads: list[threading.Thread] = []

    # ------------------------------------------------------------------ events
    def emit(self, etype: str, data: dict, t_ns: int | None = None, source: str = "system",
             redacted: str | None = None, open_session: bool = False) -> str | None:
        """Write one event. Returns its event_id, or None if no session is open."""
        with self.lock:
            if t_ns is None:
                t_ns = perf()
            session = self.session
            if session is None:
                if not open_session or self.stop_event.is_set():
                    return None
                session = self._start_session(t_ns)
            if t_ns < session.start_perf_ns:
                t_ns = session.start_perf_ns
            wall = session.wall_ns(t_ns)
            session.seq += 1
            event_id = uuid7(wall)
            session.write_event({
                "schema": SCHEMA_VERSION,
                "event_id": event_id,
                "seq": session.seq,
                "ts_utc": utc_iso(wall),
                "ts_mono_us": session.mono_us(t_ns),
                "session_id": session.session_id,
                "device_id": self.device["device_id"],
                "user_id": self.device["user_id"],
                "device_type": self.device["device_type"],
                "os": self.device["os"],
                "os_version": self.device["os_version"],
                "app": self.app_field,
                "window": self.window_field,
                "display": self.display_field,
                "type": etype,
                "source": source,
                "privacy": {"redacted": True, "reason": redacted} if redacted else {"redacted": False},
                "data": data,
            })
            if wall > session.last_wall_ns:
                session.last_wall_ns = wall
            self.totals[etype] += 1
            self.window[etype] += 1
            self.last_event_wall_ns = wall
            return event_id

    def _start_session(self, t_ns: int) -> Session:
        wall = precise_wall_ns() - (perf() - t_ns)
        self.session = Session(self.root, self.device, self.config, t_ns, wall)
        log.info("session started %s", self.session.session_id)
        self.emit("recorder", {
            "action": "session_start", "recorder_version": __version__,
            "config": {"capture": self.config["capture"], "session": self.config["session"]},
            "displays": self.device.get("displays"),
            "elements_available": self.elements_available,
            "video": self.config["video"] if self.video else None,
        }, t_ns)
        if self.focus_hwnd and not self.paused:
            # Restate what is in front, so every session can be read on its own.
            self.emit("app_focus", {"reason": "session_start", "previous_app": None,
                                    "previous_duration_ms": None}, t_ns, redacted=self.blocked_reason)
        return self.session

    def _end_session(self, reason: str) -> None:
        with self.lock:
            if self.session is None:
                return
            if self.video:
                self.video.close_segment("session_" + reason)
            self.emit("recorder", {"action": "session_end", "reason": reason})
            log.info("session ended %s (%s)", self.session.session_id, reason)
            self.session.close(reason)
            self.session = None

    # ----------------------------------------------------------------- privacy
    def block_reason(self, exe_path: str, title: str, hwnd: int | None = None) -> str | None:
        exe = os.path.basename(exe_path or "").lower()
        if title == PROMPT_TITLE:
            return "own_window"          # the recorder's own prompt: what is typed there arrives as its answer
        if exe and exe in self._blocked_apps:
            return "blocked_app"
        if self._allowlist and exe not in self._allowed_apps:
            return "not_allowed"
        if self.matched_pattern(title):
            return "blocked_title"
        return self.site_blocks.get(hwnd) if hwnd else None

    def site_policy_active(self) -> bool:
        """True when what may be recorded in a browser depends on the site it shows."""
        return bool(self.config["capture"]["elements"] and (
            self._blocked_sites or (self._allowlist and self._allowed_sites)))

    @staticmethod
    def _host_in(host: str, entries: list[str]) -> str | None:
        for entry in entries:
            if host == entry or host.endswith("." + entry):
                return entry
        return None

    def site_verdict(self, host: str | None) -> tuple[str | None, str | None]:
        """(reason this site must not be recorded or None, the list entry that decided it)."""
        strict = self._allowlist and bool(self._allowed_sites)
        if host is None:
            # Not an address (a new tab, or text being typed): unknown site.
            return ("site_unknown", None) if strict else ("keep", None)
        entry = self._host_in(host, self._blocked_sites)
        if entry:
            return "blocked_site", entry
        if strict and not self._host_in(host, self._allowed_sites):
            return "site_not_allowed", None
        return None, None

    def matched_pattern(self, title: str) -> str | None:
        """The block-list pattern a window title matches, if any."""
        lowered = (title or "").lower()
        for pattern in self._blocked_titles:
            if pattern in lowered:
                return pattern
        return None

    def _is_blocked(self, exe_path: str, title: str) -> bool:
        return self.block_reason(exe_path, title) is not None

    # ------------------------------------------------------------- typed text
    def text_allowed(self) -> bool:
        """May typed characters be collected in the window in front right now?"""
        if self.secure_field or not self.capturing():
            return False
        exe = (self.app_field.get("exe") or "").lower()
        if exe in self._text_apps:
            return True
        return bool(self._text_sites and exe in keys.BROWSERS and self.last_domain
                    and self._host_in(self.last_domain, self._text_sites))

    def _text_key(self, t: int, vk: int, scan: int, name: str | None, char_name: str | None, held: set) -> None:
        """Follow typing in a field where text capture is allowed."""
        with self.lock:
            if not self.text_buffer and not self.text_meta:
                self.text_meta = {"start_ns": t, "edited": False, "caret_moved": False, "mark": 0}
            meta = self.text_meta
            meta["last_ns"] = t
            if char_name and not (held & {"ctrl", "alt", "win"}):
                try:
                    self.text_buffer.append(self.platform.key_text(vk, scan, "shift" in held, self.focus_hwnd))
                except Exception:
                    self.text_buffer.append("")
                if len(self.text_buffer) >= TEXT_MAX_CHARS:
                    self._flush_text("length", t)
            elif name == "backspace":
                if self.text_buffer:
                    self.text_buffer.pop()
                meta["edited"] = True
            elif name in ("enter", "tab"):
                self._flush_text(name, t)
            elif name in ("left", "right", "up", "down", "home", "end", "delete", "page_up", "page_down"):
                meta["caret_moved"] = True     # what follows may not be at the end of what came before

    def _flush_text(self, reason: str, t: int | None = None) -> None:
        """Write what was typed in the field as one redacted event."""
        with self.lock:
            text, meta = "".join(self.text_buffer), self.text_meta
            self.text_buffer, self.text_meta = [], {}
            if not text.strip() or self.session is None:
                return
            cleaned, found = redact(text)
            self.emit("text_input", {
                "text": cleaned, "chars": len(text), "ended_by": reason, "edited": meta.get("edited", False),
                "caret_moved": meta.get("caret_moved", False), "redactions": found,
                "duration_ms": (meta.get("last_ns", 0) - meta.get("start_ns", 0)) // 1_000_000,
            }, meta.get("start_ns", t), "human", redacted="on_device_redaction" if found else None)

    def _discard_text(self, since_mark: bool = False) -> None:
        with self.lock:
            if since_mark and self.text_meta:
                del self.text_buffer[self.text_meta.get("mark", 0):]
            else:
                self.text_buffer, self.text_meta = [], {}

    # --------------------------------------------------------------- away mode
    def nap(self, active_s: float, away_s: float) -> bool:
        """Wait between checks: briefly while the user is here, longer while they are away.

        The longer wait ends the moment the user returns. Returns True when the recorder is stopping.
        """
        if self.away:
            self.wake.wait(away_s)
            return self.stop_event.is_set()
        return self.stop_event.wait(active_s)

    def _update_away(self) -> None:
        away = bool(self.config["session"].get("away_mode", True)) and (self.idle or self.locked)
        if away == self.away:
            return
        self.away = away
        if away:
            self.wake.clear()
        else:
            self.wake.set()
        log.info("away mode %s", "on: checks slowed down" if away else "off: back to full speed")

    def _user_returned(self, t: int) -> None:
        """First input after an idle spell: leave away mode at once, without waiting for the next check."""
        if not self.idle:
            return
        with self.lock:
            if not self.idle:
                return
            self.idle = False
        self.emit("idle_end", {"idle_duration_s": round(time.monotonic() - self.idle_started_mono, 1)}, t)
        self._update_away()

    def capturing(self) -> bool:
        return not (self.paused or self.locked or self.blocked_reason)

    def state(self) -> str:
        if self.stop_event.is_set():
            return "stopped"
        if self.paused:
            return "paused"
        if self.locked:
            return "locked"
        if self.blocked_reason:
            return "blocked"
        if self.idle:
            return "idle"
        return "recording"

    # ------------------------------------------------------------------ sensor
    def _start_sensor(self) -> None:
        parent, child = mp.Pipe()
        capture = self.config["capture"]
        proc = mp.Process(target=self.platform.sensor_main, name="agentic-recorder-sensor",
                          args=(child, int(capture["mouse_move_hz"]), bool(capture["clipboard"]),
                                bool(capture.get("touchpad", True))), daemon=True)
        proc.start()
        child.close()
        self.sensor_proc, self.sensor_conn = proc, parent
        self.sensor_last_seen_ns = perf()

    def _restart_sensor(self, reason: str) -> None:
        log.warning("restarting sensor: %s", reason)
        self.sensor_restarts += 1
        self.hooks_ok = False
        try:
            if self.sensor_proc and self.sensor_proc.is_alive():
                self.sensor_proc.terminate()
                self.sensor_proc.join(2)
        except Exception:
            pass
        self.emit("recorder", {"action": "sensor_restarted", "reason": reason})
        self.stop_event.wait(min(10.0, 0.5 * self.sensor_restarts))  # back off if it keeps failing
        if not self.stop_event.is_set():
            self._start_sensor()

    def _ingest_loop(self) -> None:
        self._start_sensor()
        while not self.stop_event.is_set():
            try:
                if self.sensor_conn.poll(1.0 if self.away else 0.25):
                    batch = self.sensor_conn.recv()
                    self.sensor_last_seen_ns = perf()
                    for item in batch:
                        try:
                            self._handle(item)
                        except Exception:
                            log.exception("failed to handle sensor item %r", item[:3])
            except (EOFError, OSError):
                if not self.stop_event.is_set():
                    self._restart_sensor("pipe_closed")
                continue
            if not self.sensor_proc.is_alive():
                self._restart_sensor("process_exited")
            elif perf() - self.sensor_last_seen_ns > 12_000_000_000:
                self._restart_sensor("no_data_for_12s")

    def _handle(self, item: tuple) -> None:
        kind = item[0]
        if kind == "r" and item[2] == "sensor_started":
            # Both processes use the same system-wide clock; check that it is so.
            drift = perf() - item[3]["perf_ns"]
            self.sensor_offset_ns = drift if abs(drift) > 5_000_000_000 else 0
            self.hooks_ok = bool(item[3].get("hooks_ok"))
        t = item[1] + self.sensor_offset_ns

        if kind == "m":
            self._on_mouse(t, item[2], item[3], item[4], item[5], item[6])
        elif kind == "k":
            self._on_key(t, item[2], item[3], item[4], item[5])
        elif kind == "w":
            self._on_window(t, item[2], item[3])
        elif kind == "f":
            with self.lock:
                if self.text_meta:
                    self.text_meta["mark"] = len(self.text_buffer)
            if self.capturing() and self.config["capture"]["elements"]:
                self.element_requests.put(("focus", t, 0, 0, None))
        elif kind == "c":
            if self.capturing():
                self.emit("clipboard", {"formats": item[3], "sequence": item[2]}, t)
        elif kind == "g":
            # Two-finger scrolling, pinching and multi-finger swipes, read from the touchpad itself.
            self.last_input_perf_ns = t
            self._user_returned(t)
            if self.capturing():
                self.emit("touchpad_gesture", item[2], t, "human", open_session=True)
            else:
                self.dropped["input_" + self.state()] += 1
        elif kind == "s":
            self.sensor_stats = item[2]
        elif kind == "r":
            detail = item[3] if isinstance(item[3], dict) else {"detail": item[3]}
            if item[2] == "unseen_input":
                self.hooks_ok = bool(detail.get("hooks_ok"))
            self.emit("recorder", {"action": item[2], **{k: v for k, v in detail.items()
                                                         if k not in ("perf_ns", "wall_ns")}}, t)

    # ------------------------------------------------------------------- focus
    def _on_window(self, t: int, reason: str, info: dict) -> None:
        exe_path, title = info["exe_path"], info["title"]
        exe = os.path.basename(exe_path) if exe_path else None
        if self.text_buffer and not (reason.startswith("title") and info["hwnd"] == self.focus_hwnd):
            self._flush_text("window_change", t)
        is_browser = bool(exe) and exe.lower() in keys.BROWSERS
        site_policy = is_browser and self.site_policy_active()
        previous_exe = self.app_field.get("exe")
        previous_ms = (t - self.focus_since_ns) // 1_000_000
        is_title_only = reason.startswith("title") and info["hwnd"] == self.focus_hwnd
        title_key = "".join(ch for ch in title if ch.isalnum())
        cosmetic = is_title_only and title_key == self.title_key
        self.title_key = title_key
        if site_policy and not cosmetic and self._allowlist and self._allowed_sites:
            # Only listed sites may be recorded, so a page is blocked until it is known to be one.
            self.site_blocks[info["hwnd"]] = "site_unknown"
        new_block = self.block_reason(exe_path, title, info["hwnd"])
        # While the site is not yet known, a browser's title is held back: it may belong
        # to a page that turns out to be blocked.
        hold_title = site_policy and not new_block
        if cosmetic:
            shown_title = title if self.window_field.get("title") is not None else None
        else:
            shown_title = None if (new_block or hold_title) else title
            self.pending_title = (info["hwnd"], title, reason) if hold_title else None

        with self.lock:
            self.app_field = {
                "name": os.path.splitext(exe)[0] if exe else None, "exe": exe, "pid": info["pid"] or None,
            }
            self.window_field = {
                "id": info["hwnd"], "title": shown_title,
                "class": info["class"], "bounds": info["bounds"],
            }
            try:
                mon = self.platform.monitor_for_window(info["hwnd"])
                self.display_field = {"id": mon["id"], "width": mon["width"], "height": mon["height"],
                                      "scale": mon["scale"], "origin": mon["bounds"][:2]}
            except Exception:
                pass
            block_changed = new_block != self.blocked_reason
            self.blocked_reason = new_block
            if not is_title_only:
                self.focus_hwnd = info["hwnd"]
                self.focus_since_ns = t
                self.secure_field = False

        if self.paused or self.locked:
            return
        if block_changed:
            detail = {"state": "blocked_start" if new_block else "blocked_end", "reason": new_block}
            if new_block == "blocked_title":
                detail["pattern"] = self.matched_pattern(title)   # the category only; the title is withheld
            self.emit("privacy", detail, t, redacted=new_block)
            if new_block:
                self._discard_text()
                self._purge_recent(t)
        if is_browser and not cosmetic and self.config["capture"]["elements"] \
                and (new_block is None or new_block in SITE_REASONS) \
                and (site_policy or self.config["capture"].get("browser_domain", True)):
            if not is_title_only:
                self.last_domain = None
            self.element_requests.put(("url", t, info["hwnd"], 0, None))
        if is_title_only:
            # Some windows rename themselves many times a second (spinners in the title).
            # Skip changes that only alter symbols, and keep at most one event per two seconds.
            if (cosmetic or t - self.last_title_emit_ns < TITLE_MIN_INTERVAL_NS) and not block_changed:
                self.dropped["title_changes_coalesced"] += 1
                return
            if hold_title and not block_changed:
                return   # reported, with its title, once the site is known
            self.last_title_emit_ns = t
            self.emit("window_change", {"reason": reason}, t, redacted=new_block)
            return
        self.emit("app_focus", {"reason": reason, "previous_app": previous_exe,
                                "previous_duration_ms": previous_ms}, t, redacted=new_block)
        if not new_block:
            if not self.video:
                self.request_frame(t + 400_000_000, "focus", None, None)
            if self.config["capture"]["elements"]:
                self.element_requests.put(("focus", t, 0, 0, None))

    def _purge_recent(self, t: int) -> None:
        """A block just started: discard what was captured in the moments before.

        A page can appear on screen slightly before its window title changes, so
        the last half second of screenshots and held-back video frames may show it.
        """
        if self.video:
            self.video.drop_pending()
        purged = []
        with self.lock:
            for captured_ns, name, path in self.recent_frames:
                if captured_ns >= t - 600_000_000:
                    try:
                        path.unlink()
                        purged.append(name)
                    except OSError:
                        pass
            self.recent_frames.clear()
        if purged:
            self.emit("privacy", {"state": "purged_recent_frames", "files": purged}, t)

    # --------------------------------------------------------------------- keys
    def _on_key(self, t: int, down: bool, vk: int, scan: int, flags: int) -> None:
        mod = keys.MODIFIER_VKS.get(vk)
        if mod:
            if down:
                self.mods.add(mod)
            else:
                self.mods.discard(mod)
        if vk in self.swallow_vks:
            if not down:
                self.swallow_vks.discard(vk)
            return
        name = mod or keys.NAMED_VKS.get(vk)
        char_name = None if name else keys.char_key_name(vk)

        if down and char_name and {"ctrl", "alt", "shift"} <= self.mods:
            if self._hotkey(char_name.upper(), t):
                self.swallow_vks.add(vk)
                return

        source = "injected" if flags & 0x10 else "human"
        if source == "human":
            self.last_input_perf_ns = t
            self._user_returned(t)
        if not self.capturing():
            self.dropped["input_" + self.state()] += 1
            return
        if self.secure_field:
            self.dropped["keys_in_password_field"] += 1
            return

        held = self.mods - ({mod} if mod else set())
        masked = bool(char_name) and not (held & {"ctrl", "alt", "win"}) and not self.config["capture"]["text"]
        repeat = down and vk in self.keys_down
        if down:
            masked = self.keys_down.setdefault(vk, masked)   # a held key keeps its first decision
        else:
            # Record the release the way the press was recorded. Otherwise releasing Ctrl
            # before V would hide the V, and pressing Ctrl after typing a letter would reveal it.
            masked = self.keys_down.pop(vk, masked)
        data: dict = {"key": "char" if masked else (name or char_name or f"vk_{vk}"), "mods": sorted(held)}
        if repeat:
            data["repeat"] = True
        if not masked:
            data["vk"], data["scan"] = vk, scan
        if down and source == "human" and (self._text_apps or self._text_sites) and self.text_allowed():
            self._text_key(t, vk, scan, name, char_name, held)
        self.emit("key_down" if down else "key_up", data, t, source,
                  redacted="text_capture_off" if masked else None, open_session=True)

        if down and not repeat and not mod and not masked:
            key_name = name or char_name
            if key_name:
                combo = keys.combo_string(held, key_name)
                shortcut = keys.SHORTCUT_NAMES.get(combo)
                if shortcut:
                    self.emit("shortcut", {"combo": combo, "name": shortcut}, t, source)

    def _hotkey(self, letter: str, t: int) -> bool:
        hotkeys = self.config["hotkeys"]
        if letter == hotkeys["pause_toggle"]:
            if self.paused:
                self.resume("hotkey")
            else:
                self.pause("hotkey")
            return True
        for kind in ("task_start", "task_end", "mistake"):
            if letter == hotkeys[kind]:
                self.marker(kind, None, t)
                return True
        return False

    # -------------------------------------------------------------------- mouse
    def _on_mouse(self, t: int, msg: int, x: int, y: int, mouse_data: int, flags: int) -> None:
        source = "injected" if flags & 0x01 else "human"
        if source == "human":
            self.last_input_perf_ns = t
            self._user_returned(t)
        if not self.capturing():
            self.dropped["input_" + self.state()] += 1
            return

        if msg == WM_MOUSEMOVE:
            with self.lock:
                session = self.session
                if session is None:
                    session = self._start_session(t)
                session.mouse_seq += 1
                session.write_mouse({
                    "seq": session.mouse_seq, "ts_utc": utc_iso(session.wall_ns(t)),
                    "ts_mono_us": session.mono_us(t), "type": "mouse_move",
                    "device_type": self.device["device_type"], "app": self.app_field["exe"],
                    "x": x, "y": y, "source": source,
                })
                self.totals["mouse_move"] += 1
                self.window["mouse_move"] += 1
            return

        if msg in MOUSE_BUTTONS:
            etype, button = MOUSE_BUTTONS[msg]
            if button == "x":
                button = "x1" if (mouse_data >> 16) == 1 else "x2"
            data = {"x": x, "y": y, "button": button}
            target_blocked = False
            if etype == "mouse_down":
                if self.text_buffer:
                    self._flush_text("click", t)
                try:
                    target = self.platform.window_at_point(x, y)
                    target_blocked = self._is_blocked(target["exe_path"], target["title"])
                except Exception:
                    target_blocked = False
                if target_blocked:
                    data["target_blocked"] = True   # the click landed on a blocked window
            event_id = self.emit(etype, data, t, source, open_session=True)
            if etype == "mouse_down" and event_id and not target_blocked:
                capture = self.config["capture"]
                if capture["frame_on_click"]:
                    self.request_frame(t, "click", event_id, (x, y))
                    if capture["frame_after_click_ms"] and not self.video:
                        self.request_frame(t + capture["frame_after_click_ms"] * 1_000_000,
                                           "after_click", event_id, (x, y))
                if capture["elements"]:
                    self.element_requests.put(("point", t, x, y, event_id))
        elif msg in (WM_MOUSEWHEEL, WM_MOUSEHWHEEL):
            delta = (mouse_data >> 16) & 0xFFFF
            if delta >= 0x8000:
                delta -= 0x10000
            notches = round(delta / 120.0, 3)
            data = {"x": x, "y": y, "dx": notches if msg == WM_MOUSEHWHEEL else 0,
                    "dy": notches if msg == WM_MOUSEWHEEL else 0}
            self.emit("scroll", data, t, source, open_session=True)

    # ------------------------------------------------------------------- frames
    def request_frame(self, due_ns: int, trigger: str, ref: str | None, point: tuple | None) -> None:
        with self.frame_lock:
            self.frame_requests.append((due_ns, trigger, ref, point))

    def _frame_bbox(self, point: tuple | None) -> list[int] | None:
        """The screen rectangle to capture, or None if it must not be captured."""
        scope = self.config["capture"]["frame_scope"]
        virtual = self.platform.virtual_screen()
        if scope == "all":
            return virtual
        if scope == "active_window":
            bounds = self.window_field.get("bounds")
            if point is not None:
                # A click may land on a window that is not in front yet; capture that one.
                target = self.platform.window_at_point(point[0], point[1])
                if self._is_blocked(target["exe_path"], target["title"]):
                    return None
                bounds = target["bounds"]
            if not bounds:
                return None
            box = [max(bounds[0], virtual[0]), max(bounds[1], virtual[1]),
                   min(bounds[2], virtual[2]), min(bounds[3], virtual[3])]
            return box if box[2] - box[0] > 16 and box[3] - box[1] > 16 else None
        if point is not None:
            return self.platform.monitor_for_point(point[0], point[1])["bounds"]
        if self.focus_hwnd:
            return self.platform.monitor_for_window(self.focus_hwnd)["bounds"]
        return virtual

    def _frame_loop(self) -> None:
        capture = self.config["capture"]
        interval_ns = 0 if self.video else int(float(capture["frame_interval_s"]) * 1e9)
        last_periodic = 0
        last_crc = None
        while not self.nap(0.04, 2.0):
            now = perf()
            request = None
            with self.frame_lock:
                due = sorted((r for r in self.frame_requests if r[0] <= now), key=lambda r: r[0])
                if due:
                    request = due[0]
                    self.frame_requests.remove(request)
            if request is None:
                if (interval_ns > 0 and self.session is not None and not self.idle
                        and self.focus_hwnd and now - last_periodic >= interval_ns):
                    request = (now, "periodic", None, None)
                else:
                    continue
            due_ns, trigger, ref, point = request
            if not (self.capturing() and self.frames_enabled and self.session is not None):
                self.frames_skipped += 1
                continue
            if now - due_ns > STALE_REQUEST_NS:
                self.frames_skipped += 1
                self.dropped["frames_too_late"] += 1
                continue
            try:
                t0 = perf()
                bbox = self._frame_bbox(point)
                if bbox is None:
                    self.frames_skipped += 1
                    self.dropped["frames_not_allowed"] += 1
                    continue
                image, masked = self.platform.grab(bbox, self._is_blocked)
                if not self.capturing():  # focus moved to a blocked window while capturing
                    self.frames_skipped += 1
                    continue
                last_periodic = t0
                crc = zlib.crc32(image.tobytes())
                if trigger == "periodic" and crc == last_crc:
                    self.frames_skipped += 1
                    self.dropped["frames_unchanged"] += 1
                    continue
                last_crc = crc
                full_width = image.width
                max_width = int(capture["frame_max_width"])
                if max_width and image.width > max_width:
                    factor = image.width / max_width
                    if factor >= 2 and abs(factor - round(factor)) < 1e-6:
                        image = image.reduce(int(round(factor)))
                    else:
                        image = image.resize((max_width, round(image.height * max_width / image.width)), 2,
                                             reducing_gap=2.0)
                with self.lock:
                    session = self.session
                    if session is None:
                        continue
                    name = f"{session.mono_us(t0):013d}_{trigger}.jpg"
                    path = session.dir / "frames" / name
                image.save(path, "JPEG", quality=int(capture["frame_quality"]))
                with self.lock:
                    if self.session is not session:
                        continue
                    session.frames += 1
                    self.frames_saved += 1
                    self.recent_frames.append((t0, f"frames/{name}", path))
                    del self.recent_frames[:-8]
                    data = {
                        "file": f"frames/{name}", "trigger": trigger, "bounds": bbox,
                        "width": image.width, "height": image.height,
                        "scale": round(image.width / full_width, 4),
                        "masked_windows": masked, "capture_ms": (perf() - t0) // 1_000_000,
                    }
                    if ref:
                        data["ref"] = ref
                    self.emit("frame", data, t0)
            except Exception as exc:
                self.frames_skipped += 1
                self.dropped["frame_errors"] += 1
                log.warning("frame capture failed: %r", exc)

    # ----------------------------------------------------------------- elements
    def _element_loop(self) -> None:
        if not self.config["capture"]["elements"]:
            return
        try:
            inspector = self.platform.element_inspector()
            self.elements_available = True
        except Exception as exc:
            self.elements_error = repr(exc)[:200]
            log.warning("element lookup unavailable: %r", exc)
            return
        own_pid = os.getpid()
        while not self.stop_event.is_set():
            try:
                kind, t, x, y, ref = self.element_requests.get(timeout=2.0 if self.away else 0.3)
            except queue.Empty:
                continue
            if kind == "url":
                self._lookup_domain(inspector, t, x)
                continue
            if kind == "focus":
                # Only the latest focus matters; skip any that queued up behind it.
                try:
                    while True:
                        nxt = self.element_requests.get_nowait()
                        if nxt[0] != "focus":
                            self.element_requests.put(nxt)
                            break
                        kind, t, x, y, ref = nxt
                except queue.Empty:
                    pass
            if not self.capturing():
                continue
            data: dict = {"query": kind}
            if kind == "point":
                data.update({"x": x, "y": y})
            if ref:
                data["ref"] = ref
            if perf() - t > STALE_REQUEST_NS:
                data["status"] = "dropped_late"
                self.emit("element", data, t)
                continue
            started = perf()
            try:
                element = inspector.at_point(x, y) if kind == "point" else inspector.focused()
                data["status"] = "ok" if element else "none"
            except Exception as exc:
                element = None
                data["status"] = "error"
                data["error"] = type(exc).__name__
            data["lookup_ms"] = round((perf() - started) / 1e6, 1)
            if not self.capturing():
                continue   # a block or pause began while looking; the result may describe it
            if element and element.get("pid") == own_pid:
                continue
            if kind == "focus":
                was = self.secure_field
                self.secure_field = bool(element and element.get("is_password"))
                if self.secure_field and not was:
                    self._discard_text(since_mark=True)
                if self.secure_field != was:
                    self.emit("privacy", {"state": "password_field_start" if self.secure_field
                                          else "password_field_end"}, t)
            if element:
                data["element"] = element
            self.emit("element", data, t, redacted="password_field" if element and element.get("is_password") else None)

    def _lookup_domain(self, inspector, t: int, hwnd: int) -> None:
        """Find which site a browser window shows, apply the site rules, and record the host name."""
        if self.paused or self.locked or hwnd != self.focus_hwnd or perf() - t > STALE_REQUEST_NS * 2:
            return
        if self.blocked_reason is not None and self.blocked_reason not in SITE_REASONS:
            return
        try:
            address = inspector.browser_address(hwnd)
        except Exception:
            address = None
        host = keys.domain_of(address)
        verdict, entry = self.site_verdict(host) if self.site_policy_active() else (None, None)
        started = ended = False
        reveal = None
        with self.lock:
            if hwnd != self.focus_hwnd or self.paused or self.locked:
                return
            if self.blocked_reason is not None and self.blocked_reason not in SITE_REASONS:
                return
            if verdict == "keep":
                verdict = self.site_blocks.get(hwnd)       # typing in the address bar: no new information
            if verdict:
                self.site_blocks[hwnd] = verdict
                if len(self.site_blocks) > 64:
                    self.site_blocks = {hwnd: verdict}
                started = self.blocked_reason is None
                self.blocked_reason = verdict
                self.window_field = {**self.window_field, "title": None}
                self.pending_title = None
            else:
                self.site_blocks.pop(hwnd, None)
                ended = self.blocked_reason in SITE_REASONS
                self.blocked_reason = None
                if self.pending_title and self.pending_title[0] == hwnd:
                    reveal, self.pending_title = self.pending_title, None
                    self.window_field = {**self.window_field, "title": reveal[1]}
        if started:
            detail = {"state": "blocked_start", "reason": verdict}
            if entry:
                detail["pattern"] = entry          # which list entry matched, never the page itself
            self.emit("privacy", detail, t, redacted=verdict)
            self._discard_text()
            self._purge_recent(t)
        if verdict:
            return
        if ended:
            self.emit("privacy", {"state": "blocked_end", "reason": None}, t)
        if reveal:
            self.emit("window_change", {"reason": "site_known"}, t)
        if host and host != self.last_domain and self.config["capture"].get("browser_domain", True):
            self.last_domain = host
            data = {"domain": host}
            if self.config["capture"].get("full_url"):
                data["url"] = address
            self.emit("url_change", data, t)

    # ------------------------------------------------------------------- system
    def _system_loop(self) -> None:
        cfg = self.config["session"]
        idle_threshold = float(cfg["idle_threshold_s"])
        session_timeout = float(cfg["session_idle_timeout_s"])
        heartbeat_s = float(cfg["heartbeat_s"])
        last_tick_wall = time.time()
        away_tick = float(cfg.get("away_tick_s", 2.0))
        away_heartbeat = float(cfg.get("away_heartbeat_s", 60))
        last_heartbeat = last_storage = last_lock = 0.0
        self._check_storage()
        while not self.nap(0.5, away_tick):
            now_wall = time.time()
            now = time.monotonic()
            if now_wall - last_tick_wall > 30:
                # The machine slept. Close the old session; the next input opens a new one.
                self._end_session("sleep")
                log.info("woke after %.0f s", now_wall - last_tick_wall)
            last_tick_wall = now_wall

            with self.lock:
                if self.session:
                    self.session.flush()

            if self.text_buffer and perf() - self.text_meta.get("last_ns", 0) > TEXT_PAUSE_NS:
                self._flush_text("pause")
            idle_s = self.platform.idle_seconds()
            if not self.idle and idle_s >= idle_threshold:
                self.idle = True
                self.idle_started_mono = now - idle_s
                self.emit("idle_start", {"idle_s": round(idle_s, 1),
                                         "away_mode": bool(cfg.get("away_mode", True))})
                self._update_away()
            elif self.idle and idle_s < idle_threshold:
                # Normally the first input ends the idle spell at once (_user_returned);
                # this catches input the hooks cannot see.
                self.idle = False
                self.emit("idle_end", {"idle_duration_s": round(now - self.idle_started_mono, 1)})
                self._update_away()
            if self.session is not None and idle_s >= session_timeout:
                self._end_session("idle")

            if now - last_lock >= 2:
                last_lock = now
                locked = self.platform.desktop_locked()
                if locked != self.locked:
                    if locked:
                        self.emit("system", {"event": "lock"})
                        self.locked = True
                        self._end_session("lock")
                    else:
                        self.locked = False
                        log.info("unlocked")
                    self._update_away()

            if now - last_storage >= (300 if self.away else 60):
                last_storage = now
                self._check_storage()
            self._maybe_prompt()

            if now - last_heartbeat >= (away_heartbeat if self.away else heartbeat_s):
                last_heartbeat = now
                self._heartbeat()

    # ----------------------------------------------------------- intent prompt
    def _maybe_prompt(self) -> None:
        """Ask what the user is doing, at most once per interval, shortly after an application switch."""
        cfg = self.config.get("intent_prompt") or {}
        if not cfg.get("enabled") or self.prompt_running or not self.capturing() or self.idle or self.session is None:
            return
        if time.monotonic() - self.last_prompt_mono < float(cfg.get("interval_min", 30)) * 60:
            return
        now = perf()
        settled_s = (now - self.focus_since_ns) / 1e9
        if not 4 <= settled_s <= 90 or now - self.last_input_perf_ns > 5_000_000_000:
            return      # wait for a moment just after a switch, while the user is active
        self.ask_intent("after_app_switch")

    def ask_intent(self, trigger: str = "requested") -> bool:
        """Show the prompt now. The answer arrives later as an `intent_prompt` event."""
        if self.prompt_running:
            return False
        self.prompt_running = True
        self.last_prompt_mono = time.monotonic()
        self.prompts_asked += 1
        asked_ns, asked_app = perf(), self.app_field.get("exe")
        timeout_s = float((self.config.get("intent_prompt") or {}).get("timeout_s", 25))

        def run() -> None:
            outcome = {"outcome": "error", "answer": None}
            try:
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                answer_file = self.root / "health" / "prompt-answer.json"
                answer_file.unlink(missing_ok=True)
                subprocess.run(self_command("prompt", str(timeout_s), str(answer_file)),
                               timeout=timeout_s + 90, creationflags=flags,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                outcome = json.loads(answer_file.read_text(encoding="utf-8"))
                answer_file.unlink(missing_ok=True)
            except Exception as exc:
                outcome["error"] = type(exc).__name__
            finally:
                self.prompt_running = False
            answer = outcome.get("answer")
            found: dict = {}
            if answer:
                answer, found = redact(answer)
            self.emit("intent_prompt", {
                "question": "What are you working on right now?", "outcome": outcome.get("outcome"),
                "answer": answer, "trigger": trigger, "asked_app": asked_app, "redactions": found,
                "response_ms": outcome.get("response_ms"),
            }, asked_ns, "human" if answer else "system")

        threading.Thread(target=run, name="prompt", daemon=True).start()
        return True

    def _check_storage(self) -> None:
        storage = self.config["storage"]
        used, free = folder_size(self.root), disk_free(self.root)
        limit = storage["max_gb"] * 1e9
        if storage.get("prune_uploaded") and (used > 0.9 * limit or free < 1.2 * storage["min_free_gb"] * 1e9):
            current = self.session.dir if self.session else None
            removed = prune_uploaded(self.root, max(0, used - 0.7 * limit), keep=current)
            if removed["sessions"]:
                self.emit("recorder", {"action": "pruned_uploaded_sessions", **removed})
                log.info("pruned %d uploaded session(s), %.0f MB", removed["sessions"], removed["bytes"] / 1e6)
                used, free = folder_size(self.root), disk_free(self.root)
        self.storage_used, self.storage_free = used, free
        reason = None
        if used > storage["max_gb"] * 1e9:
            reason = f"data folder is over the {storage['max_gb']} GB limit"
        elif free < storage["min_free_gb"] * 1e9:
            reason = f"disk has less than {storage['min_free_gb']} GB free"
        if (reason is None) != self.frames_enabled:
            self.frames_enabled = reason is None
            self.frames_reason = reason
            self.emit("recorder", {"action": "frames_resumed" if reason is None else "frames_suspended",
                                   "reason": reason})
            log.warning("screenshots %s: %s", "resumed" if reason is None else "suspended", reason)

    def warnings(self) -> list[str]:
        out = []
        sync = cloud_sync_warning(self.root)
        if sync:
            out.append(sync)
        if not self.frames_enabled:
            out.append(f"Screenshots suspended: {self.frames_reason}.")
        if not self.hooks_ok:
            out.append("Input hooks are not installed.")
        if self.config["capture"]["elements"] and not self.elements_available and self.elements_error:
            out.append("Interface element lookup is unavailable.")
        if self.video_error:
            out.append(f"Video is off, using periodic screenshots instead: {self.video_error}")
        elif self.video and self.video.error:
            out.append(f"Video capture error: {self.video.error}")
        if (self._blocked_sites or self._allowed_sites) and not self.config["capture"]["elements"]:
            out.append("Site rules need capture.elements to be on; they are not being applied.")
        if self.uploader and self.uploader.last_error:
            out.append(f"Upload is failing: {self.uploader.last_error}")
        if self.sensor_restarts:
            out.append(f"Input sensor restarted {self.sensor_restarts} time(s).")
        return out

    def status(self) -> dict:
        with self.lock:
            session = self.session
            return {
                "ts_utc": utc_iso(precise_wall_ns()),
                "pid": os.getpid(),
                "recorder_version": __version__,
                "state": self.state(),
                "away": self.away,
                "started_utc": utc_iso(self.started_wall_ns),
                "session_id": session.session_id if session else None,
                "session_events": session.seq if session else 0,
                "last_event_utc": utc_iso(self.last_event_wall_ns) if self.last_event_wall_ns else None,
                "last_input_age_s": round(self.platform.idle_seconds(), 1),
                "app": self.app_field.get("exe"),
                "blocked_reason": self.blocked_reason,
                "password_field": self.secure_field,
                "hooks_ok": self.hooks_ok,
                "sensor_alive": bool(self.sensor_proc and self.sensor_proc.is_alive()),
                "sensor": self.sensor_stats,
                "sensor_restarts": self.sensor_restarts,
                "elements_available": self.elements_available,
                "frames_enabled": self.frames_enabled,
                "frames_saved": self.frames_saved,
                "frames_skipped": self.frames_skipped,
                "video": self.video.status() if self.video else {"enabled": False, "error": self.video_error},
                "intent_prompts_asked": self.prompts_asked,
                "upload": ({"enabled": True, "url": self.uploader.url, "files_sent": self.uploader.files_sent,
                            "bytes_sent": self.uploader.bytes_sent, "last_error": self.uploader.last_error}
                           if self.uploader else {"enabled": False}),
                "totals": dict(self.totals),
                "dropped": dict(self.dropped),
                "storage_used_bytes": getattr(self, "storage_used", 0),
                "storage_free_bytes": getattr(self, "storage_free", 0),
                "data_dir": str(self.root),
                "device_type": self.device["device_type"],
                "warnings": self.warnings(),
            }

    def _heartbeat(self) -> None:
        with self.lock:
            counts = dict(self.window)
            self.window.clear()
        self.emit("heartbeat", {
            "state": self.state(), "away": self.away, "counts": counts, "dropped": dict(self.dropped),
            "sensor": self.sensor_stats, "hooks_ok": self.hooks_ok,
            "frames_saved": self.frames_saved, "frames_skipped": self.frames_skipped,
            "video_frames": self.video.frames_total if self.video else None,
            "queues": {"frames": len(self.frame_requests), "elements": self.element_requests.qsize()},
        })
        with self.lock:
            if self.session:
                self.session.write_manifest(open_=True)
        try:
            atomic_write_json(self.root / "health" / "heartbeat.json", self.status())
        except OSError:
            log.exception("could not write heartbeat")

    # ------------------------------------------------------------------ control
    def pause(self, by: str) -> None:
        if not self.paused:
            self._flush_text("pause")
            self.emit("recorder", {"action": "pause", "by": by})
            self.paused = True
            if self.video:
                self.video.drop_pending()
            log.info("paused by %s", by)

    def resume(self, by: str) -> None:
        if self.paused:
            self.paused = False
            self.emit("recorder", {"action": "resume", "by": by})
            log.info("resumed by %s", by)

    def marker(self, kind: str, note: str | None, t_ns: int | None = None) -> None:
        self.emit("marker", {"kind": kind, **({"note": note} if note else {})}, t_ns, "human")

    def delete_last(self, minutes: float) -> dict:
        """Remove the last `minutes` of the current session from disk."""
        with self.lock:
            session = self.session
            if session is None:
                return {"events": 0, "mouse_moves": 0, "frames": 0}
            now = perf()
            cutoff = max(0, session.mono_us(now) - int(minutes * 60e6))
            removed = session.delete_since(cutoff)
            if self.video:
                removed["video_segments"] = self.video.delete_since(session, cutoff)
            self.emit("recorder", {"action": "deleted_span", "from_mono_us": cutoff,
                                   "to_mono_us": session.mono_us(now), "removed": removed}, now)
            log.info("deleted last %.1f min: %s", minutes, removed)
            return removed

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> None:
        capture = self.config["capture"]
        fixed = close_stale_sessions(self.root)
        if fixed:
            log.info("closed %d session(s) left open by an unclean shutdown", fixed)
        loops = [("elements", self._element_loop), ("ingest", self._ingest_loop),
                 ("frames", self._frame_loop), ("system", self._system_loop)]
        if self.config["video"]["enabled"]:
            try:
                from .video import VideoRecorder

                self.video = VideoRecorder(self)
                loops.append(("video", self.video.run))
            except Exception as exc:
                self.video_error = repr(exc)[:200]
                log.warning("video is unavailable, falling back to periodic screenshots: %r", exc)
        from .uploader import from_config

        self.uploader = from_config(self.root, self.config)
        if self.uploader:
            interval = float(self.config["upload"]["interval_s"])
            loops.append(("upload", lambda: self.uploader.loop(self.stop_event, interval)))
            log.info("uploading finished sessions to %s", self.uploader.url)
        with self.lock:
            self._start_session(perf())
        for name, target in loops:
            thread = threading.Thread(target=target, name=name, daemon=True)
            thread.start()
            self.threads.append(thread)
        log.info("recorder started, data in %s (text capture %s)", self.root, "on" if capture["text"] else "off")

    def stop(self, reason: str = "stop") -> None:
        if self.stop_event.is_set():
            return
        self.stop_event.set()
        self.wake.set()          # release any loop that is waiting in away mode
        for thread in self.threads:
            if thread is not threading.current_thread():
                thread.join(3)
        if self.video:
            self.video.close_segment("stop")
        self.emit("recorder", {"action": "stop", "reason": reason})
        with self.lock:
            if self.session:
                session, self.session = self.session, None
                session.close(reason)
        try:
            if self.sensor_conn:
                self.sensor_conn.send("stop")
            if self.sensor_proc:
                self.sensor_proc.join(2)
                if self.sensor_proc.is_alive():
                    self.sensor_proc.terminate()
        except Exception:
            pass
        try:
            atomic_write_json(self.root / "health" / "heartbeat.json", self.status())
        except OSError:
            pass
        log.info("recorder stopped (%s)", reason)


def read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
