"""Model-written descriptions, with a stand-in for the API client."""

import json
from types import SimpleNamespace

from test_recorder import Harness, WM_LDOWN, WM_LUP


class FakeClient:
    """Records what would be sent and answers like the Messages API."""

    def __init__(self, stop_reason="end_turn"):
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))
        self.stop_reason = stop_reason

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        answer = {"goal": "Rename the notes file", "steps": ["Open the file", "Type a new name"],
                  "outcome": "completed", "confidence": "medium", "note": ""}
        return SimpleNamespace(stop_reason=self.stop_reason, model=kwargs["model"],
                               content=[SimpleNamespace(type="thinking", thinking=""),
                                        SimpleNamespace(type="text", text=json.dumps(answer))])


def record(tmp_path, monkeypatch):
    harness = Harness(tmp_path, monkeypatch)
    harness.rec._text_apps = {"notepad.exe"}
    for _ in range(3):
        harness.mouse(WM_LDOWN, 30, 40)
        harness.mouse(WM_LUP, 30, 40)
    for ch in "REPORT":
        harness.rec._handle(("k", harness.tick(), True, ord(ch), 0, 0))
        harness.rec._handle(("k", harness.tick(), False, ord(ch), 0, 0))
    harness.tap("enter")
    harness.key("ctrl"); harness.tap("c"); harness.key("ctrl", False)
    session_dir = harness.rec.session.dir
    harness.close()
    return session_dir


def test_dry_run_sends_nothing_and_shows_the_digest(tmp_path, monkeypatch):
    from agentic_recorder.describe import describe_session

    session_dir = record(tmp_path, monkeypatch)
    client = FakeClient()
    result = describe_session(tmp_path, session_dir, client=client, send=False)
    assert client.calls == [] and result["sent"] == 0 and result["segments"] == 1
    digest = result["digests"][0]
    assert "switched to notepad.exe" in digest or "clicked" in digest
    assert "pressed ctrl+c (copy)" in digest and 'typed: "report"' in digest
    assert not (tmp_path / "labels" / f"{session_dir.name}.model.jsonl").exists()


def test_send_writes_layer_three_labels(tmp_path, monkeypatch):
    from agentic_recorder.describe import MODEL, describe_session
    from agentic_recorder.labels import read_labels

    session_dir = record(tmp_path, monkeypatch)
    client = FakeClient()
    result = describe_session(tmp_path, session_dir, client=client, send=True)
    assert result["sent"] == 1 and result["labels"] == 1 and result["errors"] == []
    call = client.calls[0]
    assert call["model"] == MODEL == "claude-opus-5-5"
    assert call["output_config"]["format"]["type"] == "json_schema" and call["output_config"]["effort"] == "medium"
    assert call["fallbacks"] == "default" and "thinking" not in call
    assert call["messages"][0]["content"].startswith("Digest of the recording:")
    (label,) = [l for l in read_labels(tmp_path, session_dir.name) if l["type"] == "task_description"]
    assert label["layer"] == 3 and label["data"]["goal"] == "Rename the notes file" and label["confidence"] == 0.6


def test_a_declined_request_writes_no_label(tmp_path, monkeypatch):
    from agentic_recorder.describe import describe_session

    session_dir = record(tmp_path, monkeypatch)
    result = describe_session(tmp_path, session_dir, client=FakeClient(stop_reason="refusal"), send=True)
    assert result["labels"] == 0 and result["errors"] == ["the request was declined"]
