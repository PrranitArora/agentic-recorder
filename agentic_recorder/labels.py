"""Rule-based labels (layer 1: the user's own markers; layer 2: rules computed here).

Labels never change the recorded events. They are written to
`labels/<session_id>.jsonl`, one per line, each pointing at a span of the
session by time and by `seq`. Every label says which rule made it and how
confident the rule is, so later stages (a model, a human reviewer) can filter.

Layer 1 comes from the user's own markers. Layer 2 is computed here. Layer 3
(a vision-language model writing goals and step descriptions) is not
implemented; `activity_segment` labels are the candidate spans it would start from.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

from .verify import session_events

RULES_VERSION = 1
SIGN_IN_PATTERNS = {"sign in", "log in", "login", "password"}
INPUT_TYPES = {"key_down", "mouse_down", "scroll"}
MODIFIERS = {"ctrl", "alt", "shift", "win"}


def _label(session_id: str, layer: int, rule: str, kind: str, first: dict, last: dict,
           confidence: float, data: dict) -> dict:
    return {
        "schema": 1, "label_id": str(uuid.uuid4()), "session_id": session_id, "layer": layer,
        "rule": rule, "rules_version": RULES_VERSION, "type": kind,
        "start_mono_us": first["ts_mono_us"], "end_mono_us": last["ts_mono_us"],
        "start_seq": first["seq"], "end_seq": last["seq"], "confidence": confidence, "data": data,
    }


def label_events(events: list[dict]) -> list[dict]:
    """Compute every rule label for one session's events."""
    if not events:
        return []
    ordered = sorted(events, key=lambda e: (e["ts_mono_us"], e["seq"]))
    session_id = ordered[0]["session_id"]
    labels: list[dict] = []

    def add(layer, rule, kind, first, last, confidence, data):
        labels.append(_label(session_id, layer, rule, kind, first, last, confidence, data))

    # --- layer 1: what the user marked ------------------------------------
    task_start = None
    for e in ordered:
        if e["type"] != "marker":
            continue
        kind = e["data"].get("kind")
        if kind == "task_start":
            task_start = e
        elif kind == "task_end" and task_start is not None:
            add(1, "user_markers", "task", task_start, e, 1.0, {"note": task_start["data"].get("note")})
            task_start = None
        elif kind == "mistake":
            add(1, "user_markers", "mistake", e, e, 1.0, {"note": e["data"].get("note")})
        elif kind == "note":
            add(1, "user_markers", "note", e, e, 1.0, {"note": e["data"].get("note")})

    intents = [e for e in ordered if e["type"] == "intent_prompt" and e["data"].get("answer")]
    for e in intents:
        add(1, "intent_prompt", "intent", e, e, 1.0, {"answer": e["data"]["answer"], "asked_app": e["data"].get("asked_app")})

    # --- activity segments: stretches of use between interruptions --------
    breaks = {"idle_start", "idle_end"}
    own_window_open = False
    segment: list[dict] = []

    def close_segment():
        inputs = [e for e in segment if e["type"] in INPUT_TYPES]
        if len(inputs) < 3:
            return
        apps: list[str] = []
        for e in segment:
            exe = (e.get("app") or {}).get("exe")
            if e["type"] in INPUT_TYPES and exe and (not apps or apps[-1] != exe):
                apps.append(exe)
        stated = [e["data"]["answer"] for e in intents
                  if inputs[0]["ts_mono_us"] <= e["ts_mono_us"] <= inputs[-1]["ts_mono_us"]]
        add(2, "activity_segments", "activity_segment", inputs[0], inputs[-1], 0.5, {
            "stated_intents": stated,
            "app_chain": apps, "distinct_apps": len(set(apps)), "app_switches": max(0, len(apps) - 1),
            "key_presses": sum(1 for e in inputs if e["type"] == "key_down"),
            "clicks": sum(1 for e in inputs if e["type"] == "mouse_down"),
            "scrolls": sum(1 for e in inputs if e["type"] == "scroll"),
            "shortcuts": sum(1 for e in segment if e["type"] == "shortcut"),
            "injected_inputs": sum(1 for e in inputs if e["source"] == "injected"),
        })

    for e in ordered:
        interruption = e["type"] in breaks or (
            e["type"] == "recorder" and e["data"].get("action") in ("pause", "resume")) or (
            e["type"] == "privacy" and e["data"].get("state") in ("blocked_start", "blocked_end")
            and e["data"].get("reason") != "own_window" and not own_window_open)
        if e["type"] == "privacy" and e["data"].get("state") in ("blocked_start", "blocked_end"):
            own_window_open = e["data"].get("state") == "blocked_start" and e["data"].get("reason") == "own_window"
        if interruption:
            close_segment()
            segment = []
        else:
            segment.append(e)
    close_segment()

    # --- corrections: the person undid or retyped something ---------------
    def runs(match, ends_run, max_gap_us, minimum):
        """Groups of matching events that are close in time and not broken by other input."""
        run: list[dict] = []
        for e in ordered:
            if match(e):
                if run and e["ts_mono_us"] - run[-1]["ts_mono_us"] > max_gap_us:
                    if len(run) >= minimum:
                        yield run
                    run = []
                run.append(e)
            elif run and ends_run(e):
                if len(run) >= minimum:
                    yield run
                run = []
        if len(run) >= minimum:
            yield run

    def typing_or_click(e):
        return e["type"] == "mouse_down" or (e["type"] == "key_down" and e["data"].get("key") == "char")

    def other_key_or_click(e):
        return e["type"] == "mouse_down" or (
            e["type"] == "key_down" and e["data"].get("key") not in MODIFIERS | {"backspace"})

    for run in runs(lambda e: e["type"] == "shortcut" and e["data"].get("name") == "undo",
                    typing_or_click, 5_000_000, 1):
        add(2, "corrections", "correction", run[0], run[-1], 0.8,
            {"signal": "undo", "count": len(run), "app": (run[0].get("app") or {}).get("exe")})
    for run in runs(lambda e: e["type"] == "key_down" and e["data"].get("key") == "backspace",
                    other_key_or_click, 2_000_000, 3):
        add(2, "corrections", "correction", run[0], run[-1], 0.5,
            {"signal": "backspace_run", "count": len(run), "app": (run[0].get("app") or {}).get("exe")})
    for e in ordered:
        if e["type"] == "shortcut" and e["data"].get("name") == "back":
            add(2, "corrections", "correction", e, e, 0.4, {"signal": "navigate_back", "app": (e.get("app") or {}).get("exe")})
        elif e["type"] == "key_down" and e["data"].get("key") == "escape" and not e["data"].get("repeat"):
            add(2, "corrections", "correction", e, e, 0.3, {"signal": "escape", "app": (e.get("app") or {}).get("exe")})

    # --- copy in one place, paste in another ------------------------------
    last_copy = None
    for e in ordered:
        if e["type"] != "shortcut":
            continue
        name = e["data"].get("name")
        if name in ("copy", "cut"):
            last_copy = e
        elif name == "paste" and last_copy is not None and e["ts_mono_us"] - last_copy["ts_mono_us"] <= 300_000_000:
            source, target = (last_copy.get("app") or {}).get("exe"), (e.get("app") or {}).get("exe")
            add(2, "copy_paste", "copy_paste", last_copy, e, 0.7, {
                "from_app": source, "to_app": target, "cross_app": source != target,
                "seconds_between": round((e["ts_mono_us"] - last_copy["ts_mono_us"]) / 1e6, 1)})

    # --- barriers: a sign-in or password page came up ---------------------
    opened = None
    for e in ordered:
        if e["type"] != "privacy":
            continue
        state = e["data"].get("state")
        if state == "blocked_start" and e["data"].get("pattern") in SIGN_IN_PATTERNS:
            opened = e
        elif state == "blocked_end" and opened is not None:
            add(2, "barriers", "barrier", opened, e, 0.5, {
                "kind": "sign_in", "app": (opened.get("app") or {}).get("exe"),
                "seconds": round((e["ts_mono_us"] - opened["ts_mono_us"]) / 1e6, 1)})
            opened = None
        elif state == "password_field_start":
            add(2, "barriers", "barrier", e, e, 0.7, {"kind": "password_field", "app": (e.get("app") or {}).get("exe")})

    # --- input that software produced, not a person -----------------------
    run: list[dict] = []
    for e in ordered + [None]:
        injected = e is not None and e["type"] in INPUT_TYPES and e["source"] == "injected"
        human = e is not None and e["type"] in INPUT_TYPES and e["source"] == "human"
        if injected:
            run.append(e)
        elif (human or e is None) and run:
            if len(run) >= 3:
                add(2, "synthetic_input", "synthetic_input", run[0], run[-1], 0.9,
                    {"count": len(run), "app": (run[0].get("app") or {}).get("exe")})
            run = []

    labels.sort(key=lambda label: (label["start_mono_us"], label["type"]))
    return labels



def label_session(root: Path, session_dir: Path) -> tuple[Path, list[dict]]:
    """Label one session and write `labels/<session_id>.jsonl`. Returns the path and the labels."""
    labels = label_events(session_events(session_dir))
    out = root / "labels" / f"{session_dir.name}.jsonl"
    out.parent.mkdir(exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="\n") as handle:
        for label in labels:
            handle.write(json.dumps(label, separators=(",", ":"), ensure_ascii=False) + "\n")
    return out, labels


def read_labels(root: Path, session_id: str) -> list[dict]:
    labels = []
    # Rule labels, then model-written ones if `describe --send` has been run.
    for path in (root / "labels" / f"{session_id}.jsonl", root / "labels" / f"{session_id}.model.jsonl"):
        if not path.is_file():
            continue
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                try:
                    labels.append(json.loads(line))
                except ValueError:
                    pass
    return labels
