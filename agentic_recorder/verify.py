"""Checks that a recorded session is complete and internally consistent."""

from __future__ import annotations

import json
import re
from pathlib import Path

REQUIRED = ("schema", "event_id", "seq", "ts_utc", "ts_mono_us", "session_id", "device_id", "user_id",
            "device_type", "os", "app", "window", "display", "type", "source", "privacy", "data")
# Written in the order they happened; frames, elements and status events are not.
INPUT_TYPES = {"key_down", "key_up", "mouse_down", "mouse_up", "scroll", "app_focus", "window_change", "clipboard"}
SESSION_ID = re.compile(r"^s_[0-9_]+$")
CLICK_FRAME_WINDOW_US = 200_000


def read_jsonl(path: Path):
    """Yield (line_number, object or None) for each line of a JSON Lines file."""
    with open(path, encoding="utf-8") as handle:
        for number, line in enumerate(handle, 1):
            complete = line.endswith("\n")
            line = line.strip()
            if not line:
                continue
            try:
                yield number, json.loads(line)
            except ValueError:
                if complete:  # an unfinished last line is still being written, not corrupt
                    yield number, None


def session_events(session_dir: Path) -> list[dict]:
    events = []
    for part in sorted(session_dir.glob("events-*.jsonl")):
        events.extend(obj for _, obj in read_jsonl(part) if obj is not None)
    return events


def list_sessions(root: Path) -> list[dict]:
    """Manifests of every session, oldest first."""
    out = []
    for manifest_path in sorted((root / "sessions").glob("*/*/session.json")):
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        manifest["path"] = str(manifest_path.parent)
        out.append(manifest)
    out.sort(key=lambda m: m.get("start_utc", ""))
    return out


def find_session_dir(root: Path, session_id: str) -> Path | None:
    if not SESSION_ID.match(session_id):
        return None
    matches = list((root / "sessions").glob(f"*/{session_id}"))
    return matches[0] if matches else None


def find_sessions(root: Path, which: str) -> list[Path]:
    sessions = list_sessions(root)
    if which == "all":
        return [Path(s["path"]) for s in sessions]
    if which == "latest":
        return [Path(sessions[-1]["path"])] if sessions else []
    found = find_session_dir(root, which)
    return [found] if found else []


def verify_session(session_dir: Path) -> dict:
    """Run every check on one session and return a report."""
    checks: list[dict] = []

    def add(name: str, status: str, detail: str, **values) -> None:
        checks.append({"name": name, "status": status, "detail": detail, **values})

    manifest = {}
    try:
        manifest = json.loads((session_dir / "session.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        add("manifest", "fail", "session.json is missing or unreadable")

    events: list[dict] = []
    bad_lines = 0
    for part in sorted(session_dir.glob("events-*.jsonl")):
        for _, obj in read_jsonl(part):
            if obj is None:
                bad_lines += 1
            else:
                events.append(obj)
    mouse: list[dict] = []
    for part in sorted(session_dir.glob("mouse-*.jsonl")):
        for _, obj in read_jsonl(part):
            if obj is None:
                bad_lines += 1
            else:
                mouse.append(obj)
    add("readable", "pass" if not bad_lines else "fail",
        f"{len(events)} events and {len(mouse)} mouse moves read; {bad_lines} unreadable line(s)",
        events=len(events), mouse_moves=len(mouse))
    if not events:
        add("has_events", "fail", "the session contains no events")
        return _finish(session_dir, manifest, checks)

    # Every event carries the fields the schema promises.
    missing = sum(1 for e in events if any(k not in e for k in REQUIRED))
    no_time = sum(1 for e in events if not e.get("ts_utc") or not isinstance(e.get("ts_mono_us"), int))
    no_device = sum(1 for e in events if not e.get("device_type"))
    add("required_fields", "pass" if not (missing or no_time or no_device) else "fail",
        f"{missing} event(s) missing a field, {no_time} without a timestamp, {no_device} without a device type")

    # The application is known on every event after the first focus report.
    first_focus = next((i for i, e in enumerate(events) if e["type"] == "app_focus"), None)
    after = events[first_focus:] if first_focus is not None else events
    with_app = sum(1 for e in after if (e.get("app") or {}).get("exe"))
    share = with_app / len(after) if after else 0.0
    add("application_known", "pass" if share >= 0.99 else ("warn" if share >= 0.9 else "fail"),
        f"{share:.1%} of events after the first focus report name the application", share=round(share, 4))

    # Sequence numbers: a gap means events were lost, unless a deletion explains it.
    gaps = explained = 0
    for prev, cur in zip(events, events[1:]):
        if cur["seq"] != prev["seq"] + 1:
            if cur["type"] == "recorder" and cur["data"].get("action") == "deleted_span":
                explained += 1
            else:
                gaps += 1
    add("sequence", "pass" if not gaps else "fail",
        f"{gaps} unexplained gap(s) in seq; {explained} explained by user deletion", gaps=gaps)

    # Input events must be in time order.
    backwards = 0
    last = -1
    for e in events:
        if e["type"] in INPUT_TYPES:
            if e["ts_mono_us"] < last:
                backwards += 1
            last = e["ts_mono_us"]
    mouse_backwards = sum(1 for a, b in zip(mouse, mouse[1:]) if b["ts_mono_us"] < a["ts_mono_us"])
    add("time_order", "pass" if not (backwards or mouse_backwards) else "fail",
        f"{backwards} input event(s) and {mouse_backwards} mouse move(s) earlier than their predecessor")

    # Wall-clock and monotonic timestamps must agree.
    from datetime import datetime

    def wall_us(e):
        return int(datetime.fromisoformat(e["ts_utc"].replace("Z", "+00:00")).timestamp() * 1e6)

    base = wall_us(events[0]) - events[0]["ts_mono_us"]
    worst_skew = max(abs(wall_us(e) - e["ts_mono_us"] - base) for e in events[:: max(1, len(events) // 500)])
    add("clock_agreement", "pass" if worst_skew < 2000 else "fail",
        f"wall-clock and monotonic timestamps differ by at most {worst_skew} microseconds")

    # Keys and buttons: every press should have a release. Masked character keys
    # cannot be told apart, so they are counted, not paired.
    key_events = sum(1 for e in events if e["type"] in ("key_down", "key_up"))
    held_keys, orphan_keys, _ = _pairs(events, "key_down", "key_up", lambda e: e["data"].get("vk"),
                                       only=lambda e: "vk" in e["data"])
    masked_down = sum(1 for e in events if e["type"] == "key_down" and "vk" not in e["data"] and not e["data"].get("repeat"))
    masked_up = sum(1 for e in events if e["type"] == "key_up" and "vk" not in e["data"])
    held_buttons, orphan_buttons, _ = _pairs(events, "mouse_down", "mouse_up", lambda e: e["data"].get("button"))
    key_status = "pass" if held_keys <= 2 and abs(masked_down - masked_up) <= 2 else "warn"
    add("key_pairs", key_status,
        f"{key_events} key events; {held_keys} named key(s) never released, {orphan_keys} released without a press; "
        f"masked character keys: {masked_down} down, {masked_up} up")
    add("button_pairs", "pass" if held_buttons <= 1 else "warn",
        f"{held_buttons} mouse button press(es) never released, {orphan_buttons} released without a press")

    # Clicks: each should have a screenshot close in time, and an element.
    all_clicks = [e for e in events if e["type"] == "mouse_down"]
    block_starts = [e["ts_mono_us"] for e in events
                    if e["type"] == "privacy" and e["data"].get("state") == "blocked_start"]
    # A click on a blocked window, or one that brings a blocked page up within 600 ms,
    # must not have a screenshot or an element.
    clicks = [c for c in all_clicks if not c["data"].get("target_blocked")
              and not any(0 <= b - c["ts_mono_us"] <= 600_000 for b in block_starts)]
    withheld = len(all_clicks) - len(clicks)
    frames_by_ref: dict = {}
    for e in events:
        if e["type"] == "frame" and e["data"].get("trigger") == "click" and e["data"].get("ref"):
            frames_by_ref[e["data"]["ref"]] = e
    elements_by_ref = {e["data"]["ref"]: e for e in events
                       if e["type"] == "element" and e["data"].get("ref")}
    frames_suspended = any(e["type"] == "recorder" and e["data"].get("action") == "frames_suspended" for e in events)
    if clicks:
        timely = sum(1 for c in clicks
                     if c["event_id"] in frames_by_ref
                     and abs(frames_by_ref[c["event_id"]]["ts_mono_us"] - c["ts_mono_us"]) <= CLICK_FRAME_WINDOW_US)
        any_frame = sum(1 for c in clicks if c["event_id"] in frames_by_ref)
        share = timely / len(clicks)
        status = "pass" if share >= 0.9 else ("warn" if share >= 0.5 or frames_suspended else "fail")
        add("click_screenshots", status,
            f"{timely} of {len(clicks)} clicks have a screenshot within 200 ms ({any_frame} have one at all)"
            + (f"; {withheld} more led to a blocked window and were not pictured" if withheld else ""),
            share=round(share, 4))
        ok = sum(1 for c in clicks if elements_by_ref.get(c["event_id"], {}).get("data", {}).get("status") == "ok")
        looked = sum(1 for c in clicks if c["event_id"] in elements_by_ref)
        share = ok / len(clicks)
        add("click_elements", "pass" if share >= 0.8 else "warn",
            f"{ok} of {len(clicks)} clicks have an interface element ({looked} lookups returned)",
            share=round(share, 4))
    else:
        note = f"{withheld} click(s), all leading to a blocked window" if withheld else "no clicks in this session"
        add("click_screenshots", "pass", note)
        add("click_elements", "pass", note)

    # Screenshot files referenced by events must exist, and the other way round.
    purged = {name for e in events if e["type"] == "privacy" and e["data"].get("state") == "purged_recent_frames"
              for name in e["data"].get("files", [])}
    referenced = {e["data"]["file"] for e in events if e["type"] == "frame"} - purged
    on_disk = {f"frames/{p.name}" for p in (session_dir / "frames").glob("*.jpg")}
    missing_files = len(referenced - on_disk)
    stray = len(on_disk - referenced)
    add("screenshot_files", "pass" if not missing_files else "fail",
        f"{len(referenced)} screenshots referenced; {missing_files} missing on disk; {stray} file(s) not referenced")

    # Video: every segment has its file and index, and timestamps only move forward.
    segments = [e for e in events if e["type"] == "video_segment" and e["data"].get("action") == "start"]
    if segments:
        problems, total_frames, covered = [], 0, []
        empty = {e["data"]["file"] for e in events if e["type"] == "video_segment"
                 and e["data"].get("action") == "end" and e["data"].get("frames") == 0}
        for seg in segments:
            name = seg["data"]["file"]
            if name in empty:
                continue   # every frame was withheld; older recorders announced such segments
            index_path = session_dir / (name[:-4] + ".json")
            if not (session_dir / name).is_file():
                problems.append(f"{name} is missing")
                continue
            if not index_path.is_file():
                if not manifest.get("open"):
                    problems.append(f"{name} has no index")
                continue
            index = json.loads(index_path.read_text(encoding="utf-8"))
            stamps = index["frame_ts_mono_us"]
            total_frames += len(stamps)
            if any(b <= a for a, b in zip(stamps, stamps[1:])):
                problems.append(f"{name} has frame times out of order")
            if stamps:
                covered.append((stamps[0], stamps[-1]))
            try:
                import av

                with av.open(str(session_dir / name)) as container:
                    packets = sum(1 for p in container.demux(video=0) if p.size)
                if packets != len(stamps):
                    problems.append(f"{name} holds {packets} frames but its index lists {len(stamps)}")
            except ImportError:
                pass
            except Exception as exc:
                problems.append(f"{name} cannot be read ({type(exc).__name__})")
        in_video = sum(1 for c in clicks if any(a <= c["ts_mono_us"] <= b + 2_000_000 for a, b in covered))
        detail = f"{len(segments)} segment(s), {total_frames} frames"
        if clicks:
            detail += f"; {in_video} of {len(clicks)} clicks fall inside recorded video"
        if problems:
            detail += "; " + "; ".join(problems[:4])
        add("video", "fail" if problems else "pass", detail, frames=total_frames)

    # Heartbeats: a long silence means the recorder stalled.
    beats = [e for e in events if e["type"] == "heartbeat"]
    interval_us = 5_000_000
    start = next((e for e in events if e["type"] == "recorder" and e["data"].get("action") == "session_start"), None)
    if start:
        interval_us = int(start["data"].get("config", {}).get("session", {}).get("heartbeat_s", 5) * 1e6)
    stalls = sum(1 for a, b in zip(beats, beats[1:]) if b["ts_mono_us"] - a["ts_mono_us"] > 3 * interval_us)
    duration_us = events[-1]["ts_mono_us"] - events[0]["ts_mono_us"]
    expected = duration_us // interval_us
    if expected >= 2:
        coverage = len(beats) / expected
        add("heartbeat", "pass" if not stalls and coverage >= 0.8 else "fail",
            f"{len(beats)} heartbeats over {duration_us / 1e6:.0f} s; {stalls} gap(s) longer than three intervals",
            stalls=stalls)
    else:
        add("heartbeat", "pass", "session too short to judge heartbeats")

    # Sensor health reported by the recorder itself.
    unseen = [e for e in events if e["type"] == "recorder"
              and e["data"].get("action") in ("unseen_input", "hooks_reinstalled")]
    restarts = sum(1 for e in events if e["type"] == "recorder" and e["data"].get("action") == "sensor_restarted")
    slowest = max((b["data"].get("sensor", {}).get("max_cb_us", 0) for b in beats), default=0)
    hooks_bad = any(not b["data"].get("hooks_ok", True) for b in beats)
    status = "fail" if restarts or hooks_bad else ("warn" if slowest > 50_000 else "pass")
    add("sensor", status, f"{restarts} sensor restart(s), slowest hook callback {slowest} microseconds")
    unseen_s = sum(e["data"].get("unseen_input_ms", 0) for e in unseen) / 1000
    add("unseen_input", "warn" if unseen else "pass",
        f"{len(unseen)} stretch(es), about {unseen_s:.0f} s in all, where the system saw input that the recorder "
        "could not (touchpad gestures such as two-finger scrolling are not captured in some applications)"
        if unseen else "no input was seen by the system but missed by the recorder", stretches=len(unseen))

    # Manifest agrees with the files (only once the session is closed).
    if manifest and not manifest.get("open"):
        declared = manifest.get("events_total", 0)
        deleted = sum(e["data"].get("removed", {}).get("events", 0) for e in events
                      if e["type"] == "recorder" and e["data"].get("action") == "deleted_span")
        if manifest.get("end_reason") == "unclean_shutdown":
            add("manifest", "warn", "the recorder did not shut down cleanly; the session was closed afterwards")
        else:
            ok = declared - deleted == len(events)
            add("manifest", "pass" if ok else "fail",
                f"manifest declares {declared} events ({deleted} deleted by the user); {len(events)} on disk")
    elif manifest:
        add("manifest", "pass", "session is still open")

    return _finish(session_dir, manifest, checks, events)


def _pairs(events, down_type, up_type, key_of, only=None):
    held: dict = {}
    orphans = 0
    for e in events:
        etype = e["type"]
        if etype in ("privacy",) or (etype == "recorder" and e["data"].get("action") in ("pause", "deleted_span")):
            held.clear()  # input stopped being recorded; releases will be missing
        elif etype == down_type and (only is None or only(e)):
            held[key_of(e)] = e["seq"]
        elif etype == up_type and (only is None or only(e)):
            if held.pop(key_of(e), None) is None:
                orphans += 1
    return len(held), orphans, 0


def _finish(session_dir: Path, manifest: dict, checks: list[dict], events: list[dict] | None = None) -> dict:
    order = {"pass": 0, "warn": 1, "fail": 2}
    status = max((c["status"] for c in checks), key=lambda s: order[s], default="fail")
    counts: dict = {}
    for e in events or []:
        counts[e["type"]] = counts.get(e["type"], 0) + 1
    return {
        "session_id": manifest.get("session_id", session_dir.name),
        "path": str(session_dir),
        "status": status,
        "open": bool(manifest.get("open")),
        "start_utc": manifest.get("start_utc"),
        "end_utc": manifest.get("end_utc"),
        "counts": dict(sorted(counts.items())),
        "checks": checks,
    }


def format_report(report: dict) -> str:
    lines = [f"Session {report['session_id']}: {report['status'].upper()}",
             f"  {report['start_utc']} to {report['end_utc']}{' (still open)' if report['open'] else ''}"]
    for check in report["checks"]:
        lines.append(f"  [{check['status']:<4}] {check['name']:<18} {check['detail']}")
    return "\n".join(lines)
