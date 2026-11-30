"""Uploads finished sessions to an ingestion server. Off unless configured.

Only closed sessions are sent, so every file is final when it leaves the
machine. Each file goes with its SHA-256; the server refuses a mismatch and
ignores a repeat, so an interrupted upload is simply run again. Progress is
kept in `upload_state.json` inside the session folder.

Nothing is uploaded unless `upload.enabled` is true in config.json and a URL
and token are set.
"""

from __future__ import annotations

import hashlib
import json
import logging
import urllib.error
import urllib.request
from pathlib import Path

from .storage import atomic_write_json

log = logging.getLogger("agentic_recorder")
UPLOADABLE = ("session.json", "events-*.jsonl", "mouse-*.jsonl", "frames/*.jpg", "video/seg-*.mp4", "video/seg-*.json")


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


class Uploader:
    def __init__(self, root: Path, url: str, token: str, timeout: float = 60) -> None:
        self.root, self.url, self.token, self.timeout = root, url.rstrip("/"), token, timeout
        self.last_error: str | None = None
        self.files_sent = 0
        self.bytes_sent = 0

    def _request(self, method: str, path: str, data=None, headers: dict | None = None) -> dict:
        request = urllib.request.Request(self.url + path, data=data, method=method, headers={
            "Authorization": f"Bearer {self.token}", **(headers or {})})
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            return json.loads(response.read().decode("utf-8") or "{}")

    def pending_sessions(self) -> list[Path]:
        """Closed sessions that have not been fully uploaded, oldest first."""
        out = []
        for manifest_path in sorted((self.root / "sessions").glob("*/*/session.json")):
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if manifest.get("open"):
                continue
            state = self._state(manifest_path.parent)
            if not state.get("complete"):
                out.append(manifest_path.parent)
        return out

    @staticmethod
    def _state(session_dir: Path) -> dict:
        try:
            return json.loads((session_dir / "upload_state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"files": {}, "complete": False}

    def upload_session(self, session_dir: Path) -> dict:
        """Send every file of one closed session. Returns counts of what happened."""
        manifest = json.loads((session_dir / "session.json").read_text(encoding="utf-8"))
        device = manifest["device"]["device_id"]
        base = f"/v1/devices/{device}/sessions/{manifest['session_id']}"
        state = self._state(session_dir)
        remote = self._request("GET", base + "/have").get("files", {})
        sent = skipped = 0
        files = sorted({p for pattern in UPLOADABLE for p in session_dir.glob(pattern)})
        # session.json goes last: its arrival tells the server the rest is there.
        files.sort(key=lambda p: p.name == "session.json")
        for path in files:
            relative = path.relative_to(session_dir).as_posix()
            digest = sha256_of(path)
            if remote.get(relative) == digest:
                state["files"][relative] = digest
                skipped += 1
                continue
            size = path.stat().st_size
            with open(path, "rb") as handle:
                self._request("PUT", f"{base}/files/{relative}", data=handle, headers={
                    "X-Content-SHA256": digest, "Content-Length": str(size),
                    "Content-Type": "application/octet-stream"})
            state["files"][relative] = digest
            sent += 1
            self.files_sent += 1
            self.bytes_sent += size
            atomic_write_json(session_dir / "upload_state.json", state)
        self._request("POST", base + "/complete", data=b"")
        state["complete"] = True
        atomic_write_json(session_dir / "upload_state.json", state)
        return {"session_id": manifest["session_id"], "sent": sent, "already_there": skipped}

    def run_once(self) -> list[dict]:
        """Upload everything that is pending. Stops at the first failure and reports it."""
        results = []
        for session_dir in self.pending_sessions():
            try:
                results.append(self.upload_session(session_dir))
                self.last_error = None
            except (urllib.error.URLError, OSError, ValueError) as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"[:200]
                log.warning("upload of %s failed: %s", session_dir.name, self.last_error)
                results.append({"session_id": session_dir.name, "error": self.last_error})
                break
        return results

    def loop(self, stop_event, interval_s: float) -> None:
        """Run forever on a recorder thread, backing off while the server is unreachable."""
        wait = interval_s
        while not stop_event.wait(wait):
            self.run_once()
            wait = min(interval_s * 8, wait * 2) if self.last_error else interval_s


def from_config(root: Path, config: dict) -> Uploader | None:
    upload = config.get("upload") or {}
    if upload.get("enabled") and upload.get("url") and upload.get("token"):
        return Uploader(root, upload["url"], upload["token"])
    return None
