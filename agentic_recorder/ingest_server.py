"""Reference ingestion server: receives finished session files from many devices.

This is the smallest thing that plays the server's part when many
devices upload: authenticated, idempotent, resumable uploads into one store, with a
log of what arrived and a fleet status endpoint. It keeps files on local disk.
A production deployment would put object storage, a stream and a database
behind the same four endpoints.

  PUT  /v1/devices/<device>/sessions/<session>/files/<path>   upload one file
       headers: Authorization: Bearer <token>, X-Content-SHA256: <hex>
  GET  /v1/devices/<device>/sessions/<session>/have           {path: sha256} already stored
  POST /v1/devices/<device>/sessions/<session>/complete       mark the session fully uploaded
  GET  /v1/status                                             devices, sessions, bytes, last upload

Store layout: <dir>/<device>/<session>/<path>, plus <dir>/ingest.jsonl (one line per file received).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ID = re.compile(r"^[A-Za-z0-9_]{1,64}$")
FILE = re.compile(r"^(session\.json|(events|mouse)-[0-9]{3}\.jsonl|frames/[0-9]+_[a-z_]+\.jpg|video/seg-[0-9]{4}\.(mp4|json))$")
ROUTE = re.compile(r"^/v1/devices/([^/]+)/sessions/([^/]+)/(have|complete|files/(.+))$")
MAX_BYTES = 4 * 1024 ** 3


class IngestHandler(BaseHTTPRequestHandler):
    store: Path
    token: str
    log_lock: threading.Lock

    def log_message(self, *_args) -> None:
        pass

    def _reply(self, status: int, obj: dict) -> None:
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorised(self) -> bool:
        given = self.headers.get("Authorization") or ""
        return hmac.compare_digest(given, f"Bearer {self.token}")

    def _target(self):
        match = ROUTE.match(self.path.split("?")[0])
        if not match or not ID.match(match.group(1)) or not ID.match(match.group(2)):
            return None
        return match.group(1), match.group(2), match.group(3), match.group(4)

    def do_GET(self) -> None:
        if not self._authorised():
            return self._reply(HTTPStatus.UNAUTHORIZED, {"error": "bad token"})
        if self.path == "/v1/status":
            return self._reply(200, fleet_status(self.store))
        target = self._target()
        if not target or target[2] != "have":
            return self._reply(HTTPStatus.NOT_FOUND, {"error": "not found"})
        folder = self.store / target[0] / target[1]
        return self._reply(200, {"files": _read_index(folder), "complete": (folder / ".complete").exists()})

    def do_POST(self) -> None:
        if not self._authorised():
            return self._reply(HTTPStatus.UNAUTHORIZED, {"error": "bad token"})
        target = self._target()
        if not target or target[2] != "complete":
            return self._reply(HTTPStatus.NOT_FOUND, {"error": "not found"})
        folder = self.store / target[0] / target[1]
        if not (folder / "session.json").is_file():
            return self._reply(HTTPStatus.CONFLICT, {"error": "session.json has not been uploaded"})
        (folder / ".complete").write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), encoding="utf-8")
        return self._reply(200, {"ok": True})

    def do_PUT(self) -> None:
        if not self._authorised():
            return self._reply(HTTPStatus.UNAUTHORIZED, {"error": "bad token"})
        target = self._target()
        if not target or not target[3] or not FILE.match(target[3]):
            return self._reply(HTTPStatus.BAD_REQUEST, {"error": "unexpected path"})
        device, session, _, relative = target
        declared = (self.headers.get("X-Content-SHA256") or "").lower()
        try:
            length = int(self.headers.get("Content-Length") or "-1")
        except ValueError:
            length = -1
        if not re.match("^[0-9a-f]{64}$", declared) or not 0 <= length <= MAX_BYTES:
            return self._reply(HTTPStatus.BAD_REQUEST, {"error": "need X-Content-SHA256 and Content-Length"})

        folder = self.store / device / session
        index = _read_index(folder)
        if index.get(relative) == declared:
            self.rfile.read(length)           # same content already stored: accept and discard
            return self._reply(200, {"ok": True, "stored": False, "reason": "already have it"})

        destination = folder / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        partial = destination.with_name(destination.name + f".{threading.get_ident()}.part")
        digest = hashlib.sha256()
        remaining = length
        try:
            with open(partial, "wb") as handle:
                while remaining > 0:
                    chunk = self.rfile.read(min(1 << 20, remaining))
                    if not chunk:
                        break
                    digest.update(chunk)
                    handle.write(chunk)
                    remaining -= len(chunk)
            if remaining or digest.hexdigest() != declared:
                partial.unlink(missing_ok=True)
                return self._reply(HTTPStatus.BAD_REQUEST, {"error": "content does not match its SHA-256"})
            os.replace(partial, destination)
        except OSError as exc:
            partial.unlink(missing_ok=True)
            return self._reply(HTTPStatus.INSUFFICIENT_STORAGE, {"error": type(exc).__name__})
        with self.log_lock:
            index = _read_index(folder)
            index[relative] = declared
            (folder / ".index.json").write_text(json.dumps(index), encoding="utf-8")
            with open(self.store / "ingest.jsonl", "a", encoding="utf-8") as log:
                log.write(json.dumps({
                    "received_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "device_id": device,
                    "session_id": session, "file": relative, "bytes": length, "sha256": declared}) + "\n")
        return self._reply(201, {"ok": True, "stored": True})


def _read_index(folder: Path) -> dict:
    try:
        return json.loads((folder / ".index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def fleet_status(store: Path) -> dict:
    """Per-device totals, for monitoring many recorders at once."""
    devices = {}
    for device_dir in sorted(p for p in store.iterdir() if p.is_dir()) if store.exists() else []:
        sessions = [s for s in device_dir.iterdir() if s.is_dir()]
        files = total = 0
        latest = 0.0
        for session in sessions:
            for root, _dirs, names in os.walk(session):
                for name in names:
                    if name.startswith(".") or name.endswith(".part"):
                        continue
                    path = os.path.join(root, name)
                    files += 1
                    total += os.path.getsize(path)
                    latest = max(latest, os.path.getmtime(path))
        devices[device_dir.name] = {
            "sessions": len(sessions), "sessions_complete": sum(1 for s in sessions if (s / ".complete").exists()),
            "files": files, "bytes": total,
            "last_upload_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(latest)) if latest else None,
        }
    return {"devices": devices, "device_count": len(devices),
            "bytes": sum(d["bytes"] for d in devices.values())}


def serve(store: Path, token: str, host: str = "127.0.0.1", port: int = 9000) -> ThreadingHTTPServer:
    """Start the server on a background thread and return it (call .shutdown() to stop)."""
    store.mkdir(parents=True, exist_ok=True)
    handler = type("BoundIngest", (IngestHandler,), {"store": store, "token": token, "log_lock": threading.Lock()})
    server = ThreadingHTTPServer((host, port), handler, bind_and_activate=False)
    server.allow_reuse_address = False     # on Windows the default would let two servers share a port
    server.server_bind()
    server.server_activate()
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="ingest", daemon=True).start()
    return server
