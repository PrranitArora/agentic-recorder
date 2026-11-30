"""Local web server for the dashboard, the replay viewer and recorder control.

It listens on the loopback address only. Every data request must carry the
per-launch token (header, cookie or `?token=`), and the Host header must be a
loopback name, so a web page in the user's browser cannot read the recordings.
"""

from __future__ import annotations

import json
import mimetypes
import re
import secrets
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .verify import find_session_dir, list_sessions, read_jsonl, verify_session

VIEWER_DIR = Path(__file__).parent / "viewer"
FRAME_NAME = re.compile(r"^[0-9]+_[a-z_]+\.jpg$")
VIDEO_NAME = re.compile("^seg-[0-9]{4}[.]mp4$")
GROUPS = {"key_down": "keys", "key_up": "keys", "mouse_down": "clicks", "mouse_up": "clicks",
          "scroll": "scrolls", "mouse_move": "moves", "frame": "screenshots"}
ACTIVE_TYPES = {"key_down", "mouse_down", "scroll", "mouse_move"}
SLOT_S = 5


def _epoch(ts_utc: str) -> float:
    return datetime.fromisoformat(ts_utc.replace("Z", "+00:00")).timestamp()


class Overview:
    """Running totals for the dashboard, updated by reading only new lines."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.offsets: dict[str, int] = {}
        self.minutes: dict[int, Counter] = {}
        self.slots: dict[int, str] = {}
        self.types: Counter = Counter()
        self.lock = threading.Lock()

    def _consume(self, path: Path) -> None:
        key = str(path)
        offset = self.offsets.get(key, 0)
        try:
            with open(path, "rb") as handle:
                handle.seek(offset)
                chunk = handle.read()
        except OSError:
            return
        end = chunk.rfind(b"\n")
        if end < 0:
            return
        self.offsets[key] = offset + end + 1
        for raw in chunk[:end].split(b"\n"):
            if not raw:
                continue
            try:
                event = json.loads(raw)
                stamp = _epoch(event["ts_utc"])
            except (ValueError, KeyError):
                continue
            etype = event["type"]
            self.types[etype] += 1
            group = GROUPS.get(etype)
            if group:
                self.minutes.setdefault(int(stamp // 60), Counter())[group] += 1
            if etype in ACTIVE_TYPES:
                app = event.get("app")
                exe = app if isinstance(app, str) else (app or {}).get("exe")
                if exe:
                    self.slots[int(stamp // SLOT_S)] = exe

    def snapshot(self) -> dict:
        with self.lock:
            now = time.time()
            for manifest in list_sessions(self.root):
                try:
                    if now - _epoch(manifest["start_utc"]) > 36 * 3600:
                        continue
                except (KeyError, ValueError):
                    continue
                for part in sorted(Path(manifest["path"]).glob("*.jsonl")):
                    self._consume(part)
            current = int(now // 60)
            timeline = []
            for minute in range(current - 59, current + 1):
                counts = self.minutes.get(minute, {})
                timeline.append({"minute": minute * 60, **{g: counts.get(g, 0) for g in
                                                           ("keys", "clicks", "scrolls", "moves", "screenshots")}})
            day_start = int((now - 24 * 3600) // SLOT_S)
            apps: Counter = Counter()
            for slot, exe in self.slots.items():
                if slot >= day_start:
                    apps[exe] += SLOT_S
            return {
                "timeline": timeline,
                "apps": [{"app": exe, "seconds": seconds} for exe, seconds in apps.most_common(12)],
                "types": dict(self.types.most_common()),
            }


def build_replay(session_dir: Path) -> dict:
    """Everything the replay viewer needs for one session, in compact form."""
    manifest = json.loads((session_dir / "session.json").read_text(encoding="utf-8"))
    events, frames = [], []
    for part in sorted(session_dir.glob("events-*.jsonl")):
        for _, e in read_jsonl(part):
            if e is None:
                continue
            item = {
                "seq": e["seq"], "id": e["event_id"], "t": e["ts_mono_us"], "utc": e["ts_utc"],
                "type": e["type"], "source": e["source"], "app": (e.get("app") or {}).get("exe"),
                "title": (e.get("window") or {}).get("title"),
                "win": (e.get("window") or {}).get("bounds"),
                "redacted": e["privacy"].get("reason") if e["privacy"].get("redacted") else None,
                "data": e["data"],
            }
            events.append(item)
            if e["type"] == "frame":
                frames.append({"t": e["ts_mono_us"], **e["data"]})
    mouse = []
    for part in sorted(session_dir.glob("mouse-*.jsonl")):
        for _, m in read_jsonl(part):
            if m is not None:
                mouse.append([m["ts_mono_us"], m["x"], m["y"], 1 if m.get("source") == "injected" else 0])
    frames.sort(key=lambda f: f["t"])
    videos = []
    for e in events:
        if e["type"] == "video_segment" and e["data"].get("action") == "start":
            item = {"start": e["t"], "end": None, **{k: e["data"][k] for k in ("file", "bounds", "width", "height")}}
            index_path = session_dir / (e["data"]["file"][:-4] + ".json")
            if (session_dir / e["data"]["file"]).is_file():
                try:
                    index = json.loads(index_path.read_text(encoding="utf-8"))
                    item.update({"end": index["end_mono_us"], "frames": index["frames"]})
                except (OSError, ValueError):
                    pass   # still being written
                videos.append(item)
    last = max([e["t"] for e in events] + [m[0] for m in mouse] + [0])
    from .labels import read_labels

    labels = read_labels(session_dir.parent.parent.parent, manifest["session_id"])
    return {"manifest": manifest, "events": events, "mouse": mouse, "frames": frames, "videos": videos,
            "labels": labels, "duration_us": last}


class Handler(BaseHTTPRequestHandler):
    server_version = "AgenticRecorder"
    root: Path
    recorder = None
    token: str
    overview: Overview

    def log_message(self, *_args) -> None:  # keep the recorder log quiet
        pass

    # ---------------------------------------------------------------- helpers
    def _send(self, status: int, body: bytes, content_type: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _send_range(self, path: Path, content_type: str) -> None:
        """Serve a file with HTTP Range support, which video seeking needs."""
        size = path.stat().st_size
        start, end = 0, size - 1
        header = self.headers.get("Range") or ""
        match = re.match("^bytes=([0-9]*)-([0-9]*)$", header.strip())
        partial = False
        if match and (match.group(1) or match.group(2)):
            partial = True
            if match.group(1):
                start = int(match.group(1))
                end = min(int(match.group(2)), size - 1) if match.group(2) else size - 1
            else:
                start = max(0, size - int(match.group(2)))
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", content_type)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Cache-Control", "no-store")
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with open(path, "rb") as handle:
            handle.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                chunk = handle.read(min(262144, remaining))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionError):
                    return
                remaining -= len(chunk)

    def _json(self, obj, status: int = 200) -> None:
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _error(self, status: int, message: str) -> None:
        self._json({"error": message}, status)

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def _authorised(self, query: dict) -> bool:
        if self.headers.get("X-Recorder-Token") == self.token:
            return True
        if query.get("token", [""])[0] == self.token:
            return True
        cookie = self.headers.get("Cookie") or ""
        return any(part.strip() == f"rt={self.token}" for part in cookie.split(";"))

    # ------------------------------------------------------------------- GET
    def do_GET(self) -> None:
        if not self._host_ok():
            return self._error(HTTPStatus.FORBIDDEN, "bad host")
        url = urlparse(self.path)
        query = parse_qs(url.query)
        path = url.path

        if not path.startswith("/api/"):
            name = {"/": "index.html", "/replay": "replay.html"}.get(path, path.lstrip("/"))
            target = (VIEWER_DIR / name).resolve()
            if VIEWER_DIR.resolve() not in target.parents or not target.is_file():
                return self._error(HTTPStatus.NOT_FOUND, "not found")
            extra = {}
            if query.get("token", [""])[0] == self.token:
                extra["Set-Cookie"] = f"rt={self.token}; Path=/; HttpOnly; SameSite=Strict"
            content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if content_type.startswith("text/") or content_type.endswith("javascript"):
                content_type += "; charset=utf-8"
            return self._send(200, target.read_bytes(), content_type, extra)

        if not self._authorised(query):
            return self._error(HTTPStatus.UNAUTHORIZED, "missing or wrong token")
        try:
            return self._api_get(path, query)
        except Exception as exc:  # report, do not kill the thread silently
            return self._error(HTTPStatus.INTERNAL_SERVER_ERROR, repr(exc)[:300])

    def _api_get(self, path: str, query: dict) -> None:
        if path == "/api/status":
            if self.recorder is not None:
                return self._json({**self.recorder.status(), "controllable": True})
            try:
                status = json.loads((self.root / "health" / "heartbeat.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                status = {"data_dir": str(self.root), "warnings": []}
            status.update({"state": "not running", "controllable": False})
            return self._json(status)
        if path == "/api/sessions":
            return self._json(list(reversed(list_sessions(self.root)))[:500])
        if path == "/api/overview":
            return self._json(self.overview.snapshot())

        match = re.match(r"^/api/session/([^/]+)/([a-z]+)(?:/([^/]+))?$", path)
        if not match:
            return self._error(HTTPStatus.NOT_FOUND, "unknown endpoint")
        session_dir = find_session_dir(self.root, match.group(1))
        if session_dir is None:
            return self._error(HTTPStatus.NOT_FOUND, "unknown session")
        action, arg = match.group(2), match.group(3)
        if action == "replay":
            return self._json(build_replay(session_dir))
        if action == "verify":
            return self._json(verify_session(session_dir))
        if action == "raw":
            wanted = int(query.get("seq", ["0"])[0])
            for part in sorted(session_dir.glob("events-*.jsonl")):
                for _, event in read_jsonl(part):
                    if event and event["seq"] == wanted:
                        return self._json(event)
            return self._error(HTTPStatus.NOT_FOUND, "no such event")
        if action == "video" and arg and VIDEO_NAME.match(arg):
            target = session_dir / "video" / arg
            if target.is_file():
                return self._send_range(target, "video/mp4")
        if action == "frame" and arg and FRAME_NAME.match(arg):
            target = session_dir / "frames" / arg
            if target.is_file():
                return self._send(200, target.read_bytes(), "image/jpeg")
        return self._error(HTTPStatus.NOT_FOUND, "not found")

    # ------------------------------------------------------------------ POST
    def do_POST(self) -> None:
        if not self._host_ok():
            return self._error(HTTPStatus.FORBIDDEN, "bad host")
        url = urlparse(self.path)
        # Control changes state, so it needs the header or cookie, never the URL alone.
        if not self._authorised({}):
            return self._error(HTTPStatus.UNAUTHORIZED, "missing or wrong token")
        if url.path != "/api/control":
            return self._error(HTTPStatus.NOT_FOUND, "unknown endpoint")
        if self.recorder is None:
            return self._error(HTTPStatus.CONFLICT, "the recorder is not running in this process")
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self._error(HTTPStatus.BAD_REQUEST, "invalid JSON")
        action = payload.get("action")
        recorder = self.recorder
        if action == "pause":
            recorder.pause(payload.get("by", "api"))
        elif action == "resume":
            recorder.resume(payload.get("by", "api"))
        elif action == "stop":
            recorder.quit_event.set()
        elif action == "mark":
            recorder.marker(str(payload.get("kind", "note"))[:40], (payload.get("note") or None))
        elif action == "ask_intent":
            return self._json({"ok": True, "asked": recorder.ask_intent("requested")})
        elif action == "rotate_video":
            closed = recorder.video.close_segment("requested") if recorder.video else None
            return self._json({"ok": True, "closed": closed["file"] if closed else None})
        elif action == "delete_last":
            minutes = float(payload.get("minutes", 0))
            if not 0 < minutes <= 24 * 60:
                return self._error(HTTPStatus.BAD_REQUEST, "minutes must be between 0 and 1440")
            return self._json({"ok": True, "removed": recorder.delete_last(minutes)})
        else:
            return self._error(HTTPStatus.BAD_REQUEST, "unknown action")
        return self._json({"ok": True, "state": recorder.state()})


class ExclusiveServer(ThreadingHTTPServer):
    # On Windows the default lets a second program bind a port that is already in use,
    # and requests then reach whichever program bound it first. Refuse instead, so a
    # second recorder moves to another port.
    allow_reuse_address = False


def start_server(root: Path, recorder, port: int | None) -> tuple[int, str]:
    """Start the server on a background thread. Returns (port, token)."""
    token = secrets.token_urlsafe(18)
    handler = type("BoundHandler", (Handler,), {
        "root": root, "recorder": recorder, "token": token, "overview": Overview(root)})
    server = None
    for candidate in (port, 0):
        try:
            server = ExclusiveServer(("127.0.0.1", candidate or 0), handler)
            break
        except OSError:
            continue
    if server is None:
        raise OSError("could not open a local port for the dashboard")
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="server", daemon=True).start()
    return server.server_address[1], token
