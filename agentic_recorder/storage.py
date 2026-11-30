"""Session files: append-only JSON Lines, rotated, with a manifest per session."""

from __future__ import annotations

import ctypes
import json
import os
import secrets
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from . import SCHEMA_VERSION, __version__


def precise_wall_ns() -> int:
    """Wall-clock time in nanoseconds.

    On Windows the ordinary clock only advances every 1 to 16 ms, which would put
    that much error into every ts_utc. The precise system clock does not.
    """
    if sys.platform == "win32":
        filetime = ctypes.c_uint64()
        ctypes.windll.kernel32.GetSystemTimePreciseAsFileTime(ctypes.byref(filetime))
        return (filetime.value - 116444736000000000) * 100
    return time.time_ns()


def utc_iso(wall_ns: int) -> str:
    """UTC timestamp with microseconds, e.g. 2026-11-30T15:04:22.118734Z."""
    return datetime.fromtimestamp(wall_ns / 1e9, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def uuid7(wall_ns: int) -> str:
    """Time-ordered unique ID (UUID version 7 layout)."""
    ms = wall_ns // 1_000_000
    rand = secrets.token_bytes(10)
    b = ms.to_bytes(6, "big") + bytes([0x70 | (rand[0] & 0x0F), rand[1], 0x80 | (rand[2] & 0x3F)]) + rand[3:10]
    h = b.hex()
    return f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


def atomic_write_json(path: Path, obj: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def folder_size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


class Session:
    """One recording session on disk. All methods are called under the recorder's lock."""

    def __init__(self, root: Path, device: dict, config: dict, perf_ns: int, wall_ns: int) -> None:
        start = datetime.fromtimestamp(wall_ns / 1e9, tz=timezone.utc)
        self.session_id = "s_" + start.strftime("%Y%m%d_%H%M%S")
        self.dir = root / "sessions" / start.strftime("%Y-%m-%d") / self.session_id
        suffix = 1
        while self.dir.exists():
            suffix += 1
            self.dir = self.dir.with_name(f"{self.session_id}_{suffix}")
        if suffix > 1:
            self.session_id = self.dir.name
        (self.dir / "frames").mkdir(parents=True)
        self.start_perf_ns = perf_ns
        self.start_wall_ns = wall_ns
        self.seq = 0
        self.mouse_seq = 0
        self.counts: dict[str, int] = {}
        self.frames = 0
        self.bytes_written = 0
        self.last_wall_ns = wall_ns
        self._part = 0
        self._part_started = time.monotonic()
        self._rotate_bytes = int(config["session"]["rotate_mb"] * 1024 * 1024)
        self._rotate_seconds = config["session"]["rotate_minutes"] * 60
        self._events = None
        self._mouse = None
        self._events_bytes = 0
        self._device = {k: device.get(k) for k in ("device_id", "user_id", "device_type", "os", "os_version")}
        self._open_part()
        self.write_manifest(open_=True)

    # -- time ---------------------------------------------------------------
    def mono_us(self, perf_ns: int) -> int:
        return (perf_ns - self.start_perf_ns) // 1000

    def wall_ns(self, perf_ns: int) -> int:
        return self.start_wall_ns + (perf_ns - self.start_perf_ns)

    # -- files --------------------------------------------------------------
    def _open_part(self) -> None:
        self._events = open(self.dir / f"events-{self._part:03d}.jsonl", "a", buffering=1, encoding="utf-8", newline="\n")
        self._mouse = open(self.dir / f"mouse-{self._part:03d}.jsonl", "a", buffering=1, encoding="utf-8", newline="\n")
        self._events_bytes = 0
        self._part_started = time.monotonic()

    def _maybe_rotate(self) -> None:
        if self._events_bytes >= self._rotate_bytes or time.monotonic() - self._part_started >= self._rotate_seconds:
            self._events.close()
            self._mouse.close()
            self._part += 1
            self._open_part()

    def write_event(self, event: dict) -> None:
        line = json.dumps(event, separators=(",", ":"), ensure_ascii=False) + "\n"
        self._events.write(line)
        size = len(line)
        self._events_bytes += size
        self.bytes_written += size
        self.counts[event["type"]] = self.counts.get(event["type"], 0) + 1
        if self._events_bytes >= self._rotate_bytes:
            self._maybe_rotate()

    def write_mouse(self, row: dict) -> None:
        line = json.dumps(row, separators=(",", ":")) + "\n"
        self._mouse.write(line)
        self.bytes_written += len(line)
        self.counts["mouse_move"] = self.counts.get("mouse_move", 0) + 1

    def flush(self) -> None:
        if self._events:
            self._events.flush()
            self._mouse.flush()
            self._maybe_rotate()

    def write_manifest(self, open_: bool, end_reason: str | None = None) -> None:
        atomic_write_json(self.dir / "session.json", {
            "schema": SCHEMA_VERSION,
            "recorder_version": __version__,
            "session_id": self.session_id,
            "open": open_,
            "start_utc": utc_iso(self.start_wall_ns),
            "end_utc": utc_iso(self.last_wall_ns),
            "end_reason": end_reason,
            "device": self._device,
            "events_total": self.seq,
            "mouse_moves_total": self.mouse_seq,
            "frames_total": self.frames,
            "counts": dict(sorted(self.counts.items())),
            "parts": self._part + 1,
        })

    def close(self, reason: str) -> None:
        if self._events:
            self._events.close()
            self._mouse.close()
            self._events = self._mouse = None
        self.write_manifest(open_=False, end_reason=reason)

    # -- deletion -----------------------------------------------------------
    def delete_since(self, cutoff_mono_us: int) -> dict:
        """Remove everything recorded at or after `cutoff_mono_us` from this session."""
        self._events.close()
        self._mouse.close()
        removed = {"events": 0, "mouse_moves": 0, "frames": 0}
        for path in sorted(self.dir.glob("*.jsonl")):
            kept = []
            with open(path, encoding="utf-8") as handle:
                for line in handle:
                    try:
                        ts = json.loads(line).get("ts_mono_us", 0)
                    except ValueError:
                        continue
                    if ts < cutoff_mono_us:
                        kept.append(line)
                    else:
                        removed["mouse_moves" if path.name.startswith("mouse") else "events"] += 1
            with open(path, "w", encoding="utf-8", newline="\n") as handle:
                handle.writelines(kept)
        for frame in (self.dir / "frames").glob("*.jpg"):
            try:
                if int(frame.name.split("_")[0]) >= cutoff_mono_us:
                    frame.unlink()
                    removed["frames"] += 1
            except (ValueError, OSError):
                pass
        self._events = open(self.dir / f"events-{self._part:03d}.jsonl", "a", buffering=1, encoding="utf-8", newline="\n")
        self._mouse = open(self.dir / f"mouse-{self._part:03d}.jsonl", "a", buffering=1, encoding="utf-8", newline="\n")
        return removed


def close_stale_sessions(root: Path) -> int:
    """Mark sessions left open by a crash or power loss as closed."""
    fixed = 0
    for manifest_path in (root / "sessions").glob("*/*/session.json"):
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not manifest.get("open"):
            continue
        last_ts, total = manifest.get("end_utc"), 0
        for part in sorted(manifest_path.parent.glob("events-*.jsonl")):
            with open(part, encoding="utf-8") as handle:
                for line in handle:
                    total += 1
                    tail = line
            if total:
                try:
                    last_ts = json.loads(tail).get("ts_utc", last_ts)
                except ValueError:
                    pass
        manifest.update({"open": False, "end_reason": "unclean_shutdown", "end_utc": last_ts,
                         "events_on_disk": total})
        atomic_write_json(manifest_path, manifest)
        fixed += 1
    return fixed


def prune_uploaded(root: Path, bytes_to_free: float, keep: Path | None = None) -> dict:
    """Delete the oldest sessions that the server has confirmed, until enough space is freed.

    A session is only ever deleted if its `upload_state.json` says the upload completed.
    One line per deleted session is appended to `health/pruned.jsonl`.
    """
    removed = {"sessions": 0, "bytes": 0}
    for manifest_path in sorted((root / "sessions").glob("*/*/session.json")):
        if removed["bytes"] >= bytes_to_free:
            break
        session_dir = manifest_path.parent
        if keep is not None and session_dir == keep:
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            state = json.loads((session_dir / "upload_state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if manifest.get("open") or not state.get("complete"):
            continue
        size = folder_size(session_dir)
        shutil.rmtree(session_dir, ignore_errors=True)
        if session_dir.exists():
            continue
        removed["sessions"] += 1
        removed["bytes"] += size
        with open(root / "health" / "pruned.jsonl", "a", encoding="utf-8") as log_file:
            log_file.write(json.dumps({"session_id": manifest.get("session_id"), "bytes": size,
                                       "pruned_utc": utc_iso(precise_wall_ns())}) + "\n")
    return removed


def disk_free(path: Path) -> int:
    return shutil.disk_usage(path).free

