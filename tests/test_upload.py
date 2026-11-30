"""Two simulated devices upload to one ingestion server."""

from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from agentic_recorder import core
from agentic_recorder.ingest_server import fleet_status, serve
from agentic_recorder.uploader import Uploader, sha256_of
from test_recorder import Harness

TOKEN = "test-token"


@pytest.fixture
def server(tmp_path):
    store = tmp_path / "store"
    httpd = serve(store, TOKEN, port=0)
    yield f"http://127.0.0.1:{httpd.server_address[1]}", store
    httpd.shutdown()


def record_session(root, monkeypatch, device_id):
    root.mkdir()
    (root / "device.json").write_text(json.dumps({"device_id": device_id, "user_id": "u_test"}))
    harness = Harness(root, monkeypatch)
    for _ in range(5):
        harness.tap("enter")
    (harness.rec.session.dir / "frames" / "0000000000001_click.jpg").write_bytes(b"not really a jpeg")
    session_dir = harness.rec.session.dir
    harness.close()
    return session_dir


def test_two_devices_upload_to_one_store(tmp_path, monkeypatch, server):
    url, store = server
    first = record_session(tmp_path / "device_a", monkeypatch, "d_aaaa")
    second = record_session(tmp_path / "device_b", monkeypatch, "d_bbbb")
    for root in (tmp_path / "device_a", tmp_path / "device_b"):
        uploader = Uploader(root, url, TOKEN)
        results = uploader.run_once()
        assert uploader.last_error is None and results and results[0]["sent"] >= 4
        assert uploader.pending_sessions() == []          # marked complete locally
        assert uploader.run_once() == []                  # nothing left to do

    status = fleet_status(store)
    assert set(status["devices"]) == {"d_aaaa", "d_bbbb"}
    for device, session_dir in (("d_aaaa", first), ("d_bbbb", second)):
        remote = store / device / session_dir.name
        assert (remote / ".complete").exists()
        for name in ("session.json", "events-000.jsonl", "frames/0000000000001_click.jpg"):
            assert sha256_of(remote / name) == sha256_of(session_dir / name)
    received = [json.loads(line) for line in (store / "ingest.jsonl").read_text().splitlines()]
    assert {r["device_id"] for r in received} == {"d_aaaa", "d_bbbb"}


def test_interrupted_upload_resumes_without_resending(tmp_path, monkeypatch, server):
    url, store = server
    session_dir = record_session(tmp_path / "device_a", monkeypatch, "d_aaaa")
    uploader = Uploader(tmp_path / "device_a", url, TOKEN)
    uploader.upload_session(session_dir)
    (session_dir / "upload_state.json").unlink()          # as if the device forgot it had uploaded
    again = Uploader(tmp_path / "device_a", url, TOKEN)
    result = again.run_once()[0]
    assert result["sent"] == 0 and result["already_there"] >= 4


def test_server_rejects_bad_token_wrong_hash_and_odd_paths(tmp_path, server):
    url, store = server

    def put(path, body, token=TOKEN, digest=None):
        import hashlib

        request = urllib.request.Request(url + path, data=body, method="PUT", headers={
            "Authorization": f"Bearer {token}", "Content-Length": str(len(body)),
            "X-Content-SHA256": digest or hashlib.sha256(body).hexdigest()})
        try:
            return urllib.request.urlopen(request).status
        except urllib.error.HTTPError as error:
            return error.code

    base = "/v1/devices/d_x/sessions/s_1/files/"
    assert put(base + "events-000.jsonl", b"{}", token="wrong") == 401
    assert put(base + "events-000.jsonl", b"{}", digest="0" * 64) == 400
    assert put(base + "..%2F..%2Fescape.txt", b"x") == 400
    assert put(base + "notes.txt", b"x") == 400
    assert put(base + "events-000.jsonl", b"{}") == 201
    assert put(base + "events-000.jsonl", b"{}") == 200          # same content again: accepted, not rewritten
    assert not (store.parent / "escape.txt").exists()
