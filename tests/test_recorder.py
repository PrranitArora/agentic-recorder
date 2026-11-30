"""Tests of the recorder's event pipeline and privacy rules.

They feed the recorder the same tuples the input sensor sends, with a fake
operating-system layer, so nothing here touches the real keyboard, mouse or
screen.
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from agentic_recorder import core
from agentic_recorder.verify import session_events, verify_session

VK = {"a": 0x41, "c": 0x43, "z": 0x5A, "x": 0x58, "p": 0x50, "ctrl": 0xA2, "alt": 0xA4, "shift": 0xA0,
      "enter": 0x0D, "backspace": 0x08, "f5": 0x74}
WM_MOVE, WM_LDOWN, WM_LUP, WM_WHEEL = 0x0200, 0x0201, 0x0202, 0x020A


def fake_platform():
    monitor = {"id": "DISPLAY1", "bounds": [0, 0, 1920, 1080], "width": 1920, "height": 1080, "scale": 1.0}
    return SimpleNamespace(
        name="fake",
        set_dpi_aware=lambda: None,
        device_profile=lambda: {"device_type": "desktop", "os": "testos", "os_version": "1.0", "displays": [monitor]},
        monitor_for_window=lambda hwnd: monitor,
        monitor_for_point=lambda x, y: monitor,
        window_at_point=lambda x, y: {"exe_path": "C:/apps/notepad.exe", "title": "notes", "bounds": [0, 0, 800, 600]},
        key_text=lambda vk, scan, shift, hwnd: (chr(vk) if shift else chr(vk).lower()) if 0x30 <= vk <= 0x5A else " ",
        virtual_screen=lambda: [0, 0, 1920, 1080],
        idle_seconds=lambda: 0.0,
        desktop_locked=lambda: False,
    )


def window(exe="C:/apps/notepad.exe", title="notes.txt - Notepad", hwnd=100):
    return {"hwnd": hwnd, "pid": 4242, "exe_path": exe, "title": title, "class": "Window", "bounds": [0, 0, 800, 600]}


class Harness:
    """A recorder with no threads; the test plays the part of the sensor."""

    def __init__(self, tmp_path, monkeypatch, **capture):
        monkeypatch.setattr(core, "get_platform", fake_platform)
        self.rec = core.Recorder(tmp_path)
        self.rec.config["capture"].update({"elements": False, "frame_on_click": False, **capture})
        self.t = core.perf()
        with self.rec.lock:
            self.rec._start_session(self.t)
        self.focus()

    def tick(self, ms=10):
        self.t += ms * 1_000_000
        return self.t

    def focus(self, **kwargs):
        self.rec._handle(("w", self.tick(), "foreground", window(**kwargs)))

    def key(self, name, down=True, flags=0):
        self.rec._handle(("k", self.tick(), down, VK[name], 0, flags))

    def tap(self, name, flags=0):
        self.key(name, True, flags)
        self.key(name, False, flags)

    def mouse(self, msg, x=10, y=20, data=0, flags=0):
        self.rec._handle(("m", self.tick(), msg, x, y, data, flags))

    def events(self, etype=None):
        with self.rec.lock:
            self.rec.session.flush()
            events = session_events(self.rec.session.dir)
        return [e for e in events if etype is None or e["type"] == etype]

    def close(self):
        self.rec._end_session("test")


@pytest.fixture
def h(tmp_path, monkeypatch):
    harness = Harness(tmp_path, monkeypatch)
    yield harness
    if harness.rec.session:
        harness.close()


def test_every_event_has_time_device_and_application(h):
    h.tap("enter")
    h.mouse(WM_LDOWN)
    h.mouse(WM_LUP)
    events = h.events()
    assert len(events) >= 6
    for event in events:
        assert event["ts_utc"].endswith("Z") and isinstance(event["ts_mono_us"], int)
        assert event["device_type"] == "desktop"
        assert "app" in event and "window" in event and "display" in event
    after_focus = events[next(i for i, e in enumerate(events) if e["type"] == "app_focus"):]
    assert all(e["app"]["exe"] == "notepad.exe" for e in after_focus)
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))


def test_character_keys_are_masked_by_default(h):
    h.tap("a")
    downs = h.events("key_down")
    assert downs[-1]["data"]["key"] == "char"
    assert "vk" not in downs[-1]["data"] and "scan" not in downs[-1]["data"]
    assert downs[-1]["privacy"] == {"redacted": True, "reason": "text_capture_off"}
    assert "0x41" not in json.dumps(downs) and '"a"' not in json.dumps(downs[-1]["data"])


def test_named_keys_and_shortcuts_are_kept(h):
    h.tap("backspace")
    h.key("ctrl")
    h.tap("z")
    h.key("ctrl", False)
    downs = h.events("key_down")
    assert [d["data"]["key"] for d in downs] == ["backspace", "ctrl", "z"]
    shortcuts = h.events("shortcut")
    assert shortcuts[-1]["data"] == {"combo": "ctrl+z", "name": "undo"}


def test_text_capture_can_be_switched_on(tmp_path, monkeypatch):
    harness = Harness(tmp_path, monkeypatch, text=True)
    harness.tap("a")
    assert harness.events("key_down")[-1]["data"]["key"] == "a"
    harness.close()


def test_password_field_drops_keys_entirely(h):
    h.rec.secure_field = True
    h.tap("a")
    h.tap("enter")
    assert h.events("key_down") == []
    assert h.rec.dropped["keys_in_password_field"] == 4
    h.rec.secure_field = False
    h.tap("enter")
    assert len(h.events("key_down")) == 1


def test_blocked_application_records_no_input_or_title(h):
    h.focus(exe="C:/apps/Slack.exe", title="secret channel - Slack", hwnd=200)
    h.tap("enter")
    h.mouse(WM_LDOWN)
    h.mouse(WM_MOVE)
    focus = h.events("app_focus")[-1]
    assert focus["app"]["exe"] == "Slack.exe"
    assert focus["window"]["title"] is None
    assert focus["privacy"] == {"redacted": True, "reason": "blocked_app"}
    assert h.events("key_down") == [] and h.events("mouse_down") == []
    assert "secret channel" not in json.dumps(h.events())
    assert [e["data"]["state"] for e in h.events("privacy")] == ["blocked_start"]
    h.focus()
    h.tap("enter")
    assert len(h.events("key_down")) == 1
    assert [e["data"]["state"] for e in h.events("privacy")] == ["blocked_start", "blocked_end"]


def test_blocked_title_pattern_hides_the_title(h):
    h.focus(exe="C:/apps/chrome.exe", title="Inbox (28) - someone@example.com", hwnd=300)
    focus = h.events("app_focus")[-1]
    assert focus["privacy"]["reason"] == "blocked_title" and focus["window"]["title"] is None
    assert "someone@example.com" not in json.dumps(h.events())


def test_injected_input_is_flagged(h):
    h.tap("enter", flags=0x10)
    h.mouse(WM_LDOWN, flags=0x01)
    assert h.events("key_down")[-1]["source"] == "injected"
    assert h.events("mouse_down")[-1]["source"] == "injected"
    h.tap("enter")
    assert h.events("key_down")[-1]["source"] == "human"


def test_mouse_buttons_scroll_and_moves(h):
    h.mouse(WM_MOVE, 5, 6)
    h.mouse(WM_LDOWN, 7, 8)
    h.mouse(WM_LUP, 7, 8)
    h.mouse(WM_WHEEL, 7, 8, data=(-120 & 0xFFFF) << 16)
    assert h.events("mouse_down")[-1]["data"] == {"x": 7, "y": 8, "button": "left"}
    assert h.events("scroll")[-1]["data"]["dy"] == -1.0
    with h.rec.lock:
        h.rec.session.flush()
        rows = [json.loads(line) for line in (h.rec.session.dir / "mouse-000.jsonl").read_text().splitlines()]
    assert rows == [{**rows[0], "x": 5, "y": 6, "type": "mouse_move", "device_type": "desktop", "app": "notepad.exe"}]


def test_pause_stops_capture_and_hotkey_toggles_it(h):
    for name in ("ctrl", "alt", "shift"):
        h.key(name)
    h.tap("p")                      # Ctrl+Alt+Shift+P pauses
    for name in ("ctrl", "alt", "shift"):
        h.key(name, False)
    assert h.rec.paused
    before = len(h.events())
    h.tap("enter")
    h.mouse(WM_LDOWN)
    assert len(h.events()) == before
    h.rec.resume("test")
    h.tap("enter")
    actions = [e["data"]["action"] for e in h.events("recorder")]
    assert "pause" in actions and "resume" in actions
    assert not any(e["data"].get("key") == "p" for e in h.events("key_down"))


def test_marker_hotkey(h):
    for name in ("ctrl", "alt", "shift"):
        h.key(name)
    h.tap("x")
    assert h.events("marker")[-1]["data"] == {"kind": "mistake"}


def test_cosmetic_title_changes_are_ignored(h):
    before = len(h.events("window_change"))
    for spinner in "|/-|/-":
        h.tick(3000)
        h.rec._handle(("w", h.t, "title", window(title=f"{spinner} notes.txt - Notepad")))
    assert len(h.events("window_change")) == before
    h.tick(3000)
    h.rec._handle(("w", h.t, "title", window(title="other.txt - Notepad")))
    assert len(h.events("window_change")) == before + 1


def test_delete_last_removes_events_and_is_explained(h):
    h.tap("enter")
    h.rec.session.start_perf_ns -= 120 * 1_000_000_000   # pretend the session began two minutes ago
    h.t = core.perf()
    h.tap("backspace")
    removed = h.rec.delete_last(1)
    assert removed["events"] >= 2
    keys = [e["data"]["key"] for e in h.events("key_down")]
    assert "backspace" not in keys
    assert h.events("recorder")[-1]["data"]["action"] == "deleted_span"
    session_dir = h.rec.session.dir
    h.close()
    report = verify_session(session_dir)
    sequence = next(c for c in report["checks"] if c["name"] == "sequence")
    assert sequence["status"] == "pass" and "1 explained" in sequence["detail"]


def test_verifier_passes_clean_session_and_catches_lost_events(h):
    for _ in range(5):
        h.tap("enter")
    session_dir = h.rec.session.dir
    h.close()
    assert verify_session(session_dir)["status"] == "pass"
    path = session_dir / "events-000.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    del lines[6]                     # lose one event from the middle
    path.write_text("".join(lines), encoding="utf-8")
    report = verify_session(session_dir)
    assert report["status"] == "fail"
    assert next(c for c in report["checks"] if c["name"] == "sequence")["status"] == "fail"


def test_unclean_shutdown_is_closed_on_next_start(tmp_path, monkeypatch):
    harness = Harness(tmp_path, monkeypatch)
    harness.tap("enter")
    session_dir = harness.rec.session.dir
    with harness.rec.lock:
        harness.rec.session.flush()
        harness.rec.session._events.close()
        harness.rec.session._mouse.close()
    from agentic_recorder.storage import close_stale_sessions

    assert close_stale_sessions(tmp_path) == 1
    manifest = json.loads((session_dir / "session.json").read_text())
    assert manifest["open"] is False and manifest["end_reason"] == "unclean_shutdown"
    harness.rec.session = None
    time.sleep(0)


def test_click_on_blocked_window_is_flagged(h, monkeypatch):
    h.rec.platform.window_at_point = lambda x, y: {
        "exe_path": "C:/apps/chrome.exe", "title": "Inbox - someone@example.com", "bounds": [0, 0, 800, 600]}
    h.rec.config["capture"]["frame_on_click"] = True
    h.mouse(WM_LDOWN, 50, 60)
    click = h.events("mouse_down")[-1]
    assert click["data"] == {"x": 50, "y": 60, "button": "left", "target_blocked": True}
    assert not [r for r in h.rec.frame_requests if r[1] in ("click", "after_click")]   # no screenshot asked for


def test_recent_screenshots_are_purged_when_a_block_starts(h):
    frame = h.rec.session.dir / "frames" / "0000000000001_click.jpg"
    frame.write_bytes(b"jpeg")
    old = h.rec.session.dir / "frames" / "0000000000000_click.jpg"
    old.write_bytes(b"jpeg")
    h.rec.recent_frames.append((h.t - 5_000_000_000, "frames/0000000000000_click.jpg", old))
    h.rec.recent_frames.append((h.t, "frames/0000000000001_click.jpg", frame))
    h.focus(exe="C:/apps/chrome.exe", title="Inbox (3)", hwnd=300)
    assert not frame.exists() and old.exists()
    purge = [e for e in h.events("privacy") if e["data"]["state"] == "purged_recent_frames"]
    assert purge and purge[0]["data"]["files"] == ["frames/0000000000001_click.jpg"]


def test_rule_labels(h):
    from agentic_recorder.labels import label_events

    h.rec.config["capture"]["text"] = False
    h.rec.marker("task_start", "write a note", h.tick())
    for _ in range(4):
        h.tap("a")
    for _ in range(4):
        h.tap("backspace")
    h.key("ctrl"); h.tap("z"); h.tap("z"); h.tap("c"); h.key("ctrl", False)
    h.focus(exe="C:/apps/excel.exe", title="Book1 - Excel", hwnd=500)
    h.key("ctrl"); h.tap("c"); h.key("ctrl", False)
    h.focus()
    h.rec._handle(("k", h.tick(), True, 0xA2, 0, 0))
    h.rec._handle(("k", h.tick(), True, 0x56, 0, 0))     # ctrl+v
    h.rec._handle(("k", h.tick(), False, 0x56, 0, 0))
    h.rec._handle(("k", h.tick(), False, 0xA2, 0, 0))
    h.focus(exe="C:/apps/chrome.exe", title="Sign in - Example", hwnd=600)
    h.focus()
    for _ in range(4):
        h.tap("enter", flags=0x10)
    h.rec.marker("task_end", None, h.tick())
    labels = label_events(h.events())
    kinds = {}
    for label in labels:
        kinds.setdefault(label["type"], []).append(label)
    assert len(kinds["task"]) == 1 and kinds["task"][0]["layer"] == 1
    signals = {l["data"]["signal"]: l["data"].get("count") for l in kinds["correction"]}
    assert signals["backspace_run"] == 4 and signals["undo"] == 2
    paste = kinds["copy_paste"][0]["data"]
    assert paste["from_app"] == "excel.exe" and paste["to_app"] == "notepad.exe" and paste["cross_app"]
    assert kinds["barrier"][0]["data"]["kind"] == "sign_in"
    assert kinds["synthetic_input"][0]["data"]["count"] == 4
    assert kinds["activity_segment"]
    for label in labels:
        assert label["start_seq"] <= label["end_seq"] and label["rule"] and 0 < label["confidence"] <= 1


def test_domain_of_accepts_addresses_and_rejects_typed_text():
    from agentic_recorder.keys import domain_of

    assert domain_of("docs.python.org/3/library/re.html") == "docs.python.org"
    assert domain_of("https://Example.com:8443/path?q=1") == "example.com"
    assert domain_of("user@mail.example.co.uk/inbox") == "mail.example.co.uk"
    assert domain_of("localhost:8765/replay") == "localhost"
    assert domain_of("how do I reset my password") is None      # typing in the address bar
    assert domain_of("password123") is None
    assert domain_of("") is None and domain_of(None) is None


def test_key_release_is_recorded_the_way_the_press_was(h):
    # Ctrl+V with Ctrl released first: the V press was a shortcut, so its release is named too.
    h.rec._handle(("k", h.tick(), True, 0xA2, 0, 0))
    h.rec._handle(("k", h.tick(), True, 0x56, 0, 0))
    h.rec._handle(("k", h.tick(), False, 0xA2, 0, 0))
    h.rec._handle(("k", h.tick(), False, 0x56, 0, 0))
    ups = h.events("key_up")
    assert ups[-1]["data"]["key"] == "v" and ups[-1]["data"]["vk"] == 0x56
    # A typed letter whose release happens with Ctrl held stays masked.
    h.rec._handle(("k", h.tick(), True, 0x41, 0, 0))
    h.rec._handle(("k", h.tick(), True, 0xA2, 0, 0))
    h.rec._handle(("k", h.tick(), False, 0x41, 0, 0))
    h.rec._handle(("k", h.tick(), False, 0xA2, 0, 0))
    release = [e for e in h.events("key_up") if e["data"]["key"] != "ctrl"][-1]
    assert release["data"]["key"] == "char" and "vk" not in release["data"]


class FakeBrowser:
    """Stands in for the element inspector: says what the address bar holds."""

    def __init__(self, address):
        self.address = address

    def browser_address(self, hwnd):
        return self.address


def browse(h, address, title, hwnd=700, reason="foreground"):
    h.rec._handle(("w", h.tick(), reason, window(exe="C:/apps/chrome.exe", title=title, hwnd=hwnd)))
    h.rec._lookup_domain(FakeBrowser(address), h.tick(), hwnd)


def test_blocked_site_is_blocked_by_host_even_with_an_innocent_title(h):
    h.rec.config["capture"]["elements"] = True
    browse(h, "https://docs.python.org/3/", "Python documentation")
    assert h.rec.blocked_reason is None
    assert h.events("url_change")[-1]["data"] == {"domain": "docs.python.org"}
    assert h.events("window_change")[-1]["window"]["title"] == "Python documentation"   # revealed once the site was known
    browse(h, "mail.google.com/mail/u/0/", "Quarterly numbers - someone", reason="title")
    assert h.rec.blocked_reason == "blocked_site"
    start = [e for e in h.events("privacy") if e["data"]["state"] == "blocked_start"][-1]
    assert start["data"]["reason"] == "blocked_site" and start["data"]["pattern"] == "mail.google.com"
    h.tap("enter")
    assert "Quarterly numbers" not in json.dumps(h.events())      # the title was never written
    assert not [e for e in h.events("key_down")]                  # and no input while blocked
    browse(h, "https://example.org/page", "Example", reason="title")
    assert h.rec.blocked_reason is None
    h.tap("enter")
    assert len(h.events("key_down")) == 1


def test_typing_in_the_address_bar_does_not_unblock(h):
    h.rec.config["capture"]["elements"] = True
    browse(h, "web.whatsapp.com", "(3) Chats")
    assert h.rec.blocked_reason == "blocked_site"
    h.rec._lookup_domain(FakeBrowser("how do i"), h.tick(), 700)     # text being typed, not an address
    assert h.rec.blocked_reason == "blocked_site"
    h.focus()                                                         # another application
    assert h.rec.blocked_reason is None
    h.rec._handle(("w", h.tick(), "foreground", window(exe="C:/apps/chrome.exe", title="(3) Chats", hwnd=700)))
    assert h.rec.blocked_reason == "blocked_site"                     # back on the same page: still blocked


def test_allowlist_mode_records_only_chosen_apps_and_sites(tmp_path, monkeypatch):
    harness = Harness(tmp_path, monkeypatch)
    rec = harness.rec
    rec._allowlist, rec._allowed_apps, rec._allowed_sites = True, {"notepad.exe", "chrome.exe"}, ["docs.python.org"]
    rec.config["capture"]["elements"] = True
    harness.focus()                                                   # notepad: allowed
    harness.tap("enter")
    assert len(harness.events("key_down")) == 1
    harness.focus(exe="C:/apps/excel.exe", title="Book1", hwnd=800)
    assert rec.blocked_reason == "not_allowed"
    harness.rec._handle(("w", harness.tick(), "foreground", window(exe="C:/apps/chrome.exe", title="Some page", hwnd=700)))
    assert rec.blocked_reason == "site_unknown"                       # blocked until the site is known
    rec._lookup_domain(FakeBrowser("https://news.example.com/"), harness.tick(), 700)
    assert rec.blocked_reason == "site_not_allowed"
    harness.rec._handle(("w", harness.tick(), "title", window(exe="C:/apps/chrome.exe", title="re docs", hwnd=700)))
    rec._lookup_domain(FakeBrowser("docs.python.org/3/library/re.html"), harness.tick(), 700)
    assert rec.blocked_reason is None
    harness.tap("enter")
    assert len(harness.events("key_down")) == 2
    assert "Some page" not in json.dumps(harness.events())
    harness.close()


def type_text(h, text):
    for ch in text:
        vk = 0x20 if ch == " " else ord(ch.upper())
        h.rec._handle(("k", h.tick(), True, vk, 0, 0))
        h.rec._handle(("k", h.tick(), False, vk, 0, 0))


def test_redaction_rules():
    from agentic_recorder.redact import redact

    text, found = redact("mail me at jane.doe@example.com or call +44 20 7946 0958, card 4111 1111 1111 1111")
    assert "jane" not in text and "7946" not in text and "4111" not in text
    assert found == {"email": 1, "number": 2}
    text, found = redact("the password is hunter2 and api key = sk-abcdefghijklmnop1234")
    assert "hunter2" not in text and "sk-abc" not in text and "password is [secret]" in text
    text, found = redact("token ghp_abcdefghijklmnopqrstuvwxyz0123 and AKIAABCDEFGHIJKLMNOP")
    assert "ghp_" not in text and "AKIA" not in text
    assert redact("meet at 10 in room 204, bring 3 copies") == ("meet at 10 in room 204, bring 3 copies", {})


def test_text_is_captured_only_where_listed_and_keys_stay_masked(h):
    type_text(h, "secret")                        # notepad is not listed yet
    assert h.events("text_input") == []
    h.rec._text_apps = {"notepad.exe"}
    type_text(h, "hello world")
    h.tap("backspace")
    h.tap("enter")
    (event,) = h.events("text_input")
    assert event["data"]["text"] == "hello worl" and event["data"]["ended_by"] == "enter"
    assert event["data"]["edited"] is True and event["data"]["chars"] == 10
    assert all(e["data"]["key"] == "char" for e in h.events("key_down") if "vk" not in e["data"])
    assert not any(e["data"].get("key") in list("helowrd") for e in h.events("key_down"))


def test_text_is_redacted_and_flushed_on_window_change_and_dropped_for_passwords(h):
    h.rec._text_apps = {"notepad.exe"}
    type_text(h, "card 4111111111111111")
    h.focus(exe="C:/apps/excel.exe", title="Book1 - Excel", hwnd=500)
    (event,) = h.events("text_input")
    assert event["data"]["text"] == "card [number]" and event["data"]["redactions"] == {"number": 1}
    assert event["privacy"] == {"redacted": True, "reason": "on_device_redaction"}
    assert event["app"]["exe"] == "notepad.exe"                    # attributed to where it was typed
    h.focus()
    type_text(h, "note")
    h.rec._handle(("f", h.tick(), 100))                            # focus moves to another field
    type_text(h, "hunter")                                         # ...which turns out to be a password field
    h.rec.secure_field = True
    h.rec._discard_text(since_mark=True)
    h.rec.secure_field = False
    h.tap("enter")
    assert [e["data"]["text"] for e in h.events("text_input")][-1] == "note"
    assert "hunter" not in json.dumps(h.events())


def test_text_on_a_listed_site_only(h):
    h.rec.config["capture"]["elements"] = True
    h.rec._text_sites = ["claude.ai"]
    browse(h, "https://example.org/", "Example")
    type_text(h, "private")
    h.tap("enter")
    assert h.events("text_input") == []
    browse(h, "https://claude.ai/new", "Claude", reason="title")
    type_text(h, "summarise this")
    h.tap("enter")
    assert [e["data"]["text"] for e in h.events("text_input")] == ["summarise this"]


def test_prompt_window_is_never_recorded_and_answer_becomes_a_label(h):
    from agentic_recorder.labels import label_events
    from agentic_recorder.prompt import TITLE

    for _ in range(3):
        h.tap("enter")
    h.focus(exe="C:/py/pythonw.exe", title=TITLE, hwnd=900)
    assert h.rec.blocked_reason == "own_window"
    type_text(h, "typing my answer")
    h.focus()
    h.rec.emit("intent_prompt", {"outcome": "answered", "answer": "writing release notes", "asked_app": "notepad.exe"},
               h.tick(), "human")
    for _ in range(3):
        h.tap("enter")
    assert not any(e["data"].get("key") == "char" for e in h.events("key_down"))
    labels = label_events(h.events())
    intent = [l for l in labels if l["type"] == "intent"]
    assert intent and intent[0]["data"]["answer"] == "writing release notes" and intent[0]["layer"] == 1
    segments = [l for l in labels if l["type"] == "activity_segment"]
    assert len(segments) == 1 and segments[0]["data"]["stated_intents"] == ["writing release notes"]


def test_only_uploaded_sessions_are_pruned(tmp_path, monkeypatch):
    from agentic_recorder.storage import prune_uploaded

    kept, gone = [], []
    for name, uploaded in (("first", True), ("second", False), ("third", True)):
        harness = Harness(tmp_path / name, monkeypatch)
        harness.tap("enter")
        session_dir = harness.rec.session.dir
        harness.close()
        if uploaded:
            (session_dir / "upload_state.json").write_text(json.dumps({"files": {}, "complete": True}))
        (gone if uploaded else kept).append((tmp_path / name, session_dir))
    for root, session_dir in gone:
        removed = prune_uploaded(root, bytes_to_free=1)
        assert removed["sessions"] == 1 and not session_dir.exists()
        assert (root / "health" / "pruned.jsonl").read_text().count("session_id") == 1
    for root, session_dir in kept:
        assert prune_uploaded(root, bytes_to_free=10**12)["sessions"] == 0 and session_dir.exists()


def test_away_mode_slows_polls_and_first_input_ends_it(h):
    import time as _time

    assert h.rec.away is False
    started = _time.monotonic()
    assert h.rec.nap(0.01, 5.0) is False and _time.monotonic() - started < 1      # here: the short wait
    h.rec.idle = True
    h.rec.idle_started_mono = _time.monotonic() - 90
    h.rec._update_away()
    assert h.rec.away is True and not h.rec.wake.is_set()
    started = _time.monotonic()
    h.rec.nap(0.01, 0.3)
    assert _time.monotonic() - started >= 0.25                                    # away: the long wait
    before = len(h.events())
    h.tap("enter")                                                                # the user comes back
    assert h.rec.idle is False and h.rec.away is False and h.rec.wake.is_set()
    new = h.events()[before:]
    assert new[0]["type"] == "idle_end" and new[0]["data"]["idle_duration_s"] >= 90
    assert new[1]["type"] == "key_down"                                           # and the key itself is recorded
    started = _time.monotonic()
    h.rec.nap(0.01, 5.0)
    assert _time.monotonic() - started < 1


def test_away_mode_follows_the_lock_screen_and_can_be_switched_off(h):
    h.rec.locked = True
    h.rec._update_away()
    assert h.rec.away is True
    h.rec.locked = False
    h.rec._update_away()
    assert h.rec.away is False
    h.rec.config["session"]["away_mode"] = False
    h.rec.idle = True
    h.rec._update_away()
    assert h.rec.away is False
    h.rec.idle = False
