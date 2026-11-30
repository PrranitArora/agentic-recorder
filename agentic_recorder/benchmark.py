"""Turn recorded sessions into benchmark-style datasets.

Four sets are written under `exports/benchmark-<time>/`, each aimed at a known
weakness of computer-use agents:

  grounding/   one sample per click: the screenshot taken at the click, the click
               point and the interface element that was clicked (role, name, box).
               The form of a GUI-grounding benchmark, drawn from real use.
  actions/     per video segment, every key, button, scroll and pointer sample as a
               row with its time in the video and the frame it falls on. Video with
               exact action labels, the kind inverse-dynamics training needs.
  recovery/    one record per correction (undo, backspace run, Escape, back), with
               the events before and after and where to find it in the video.
  tasks/       candidate task spans: the user's own markers and stretches of
               continuous activity with their chain of applications.

Only closed sessions are used. Nothing is uploaded; the export stays in the data folder.
"""

from __future__ import annotations

import bisect
import json
import shutil
import time
from collections import Counter
from pathlib import Path

from .labels import label_events, read_labels
from .verify import list_sessions, read_jsonl, session_events

GENERIC_ROLES = {"Pane", "Document", "Custom", "Window", "Group"}
CONTEXT_BEFORE_US, CONTEXT_AFTER_US = 15_000_000, 10_000_000


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, separators=(",", ":"), ensure_ascii=False) + "\n")


def _grounding(session_dir: Path, events: list[dict], out: Path) -> tuple[list[dict], Counter]:
    frames = {e["data"].get("ref"): e for e in events if e["type"] == "frame" and e["data"].get("trigger") == "click"}
    elements = {e["data"].get("ref"): e for e in events if e["type"] == "element" and e["data"].get("ref")}
    site = None
    site_at: dict[str, str | None] = {}
    for e in sorted(events, key=lambda e: e["ts_mono_us"]):
        if e["type"] == "url_change":
            site = e["data"].get("domain")
        elif e["type"] == "app_focus":
            site = None
        elif e["type"] == "mouse_down":
            site_at[e["event_id"]] = site
    rows, why = [], Counter()
    for click in (e for e in events if e["type"] == "mouse_down"):
        if click["source"] != "human":
            why["not_human"] += 1
            continue
        frame, found = frames.get(click["event_id"]), elements.get(click["event_id"])
        if frame is None or abs(frame["ts_mono_us"] - click["ts_mono_us"]) > 200_000:
            why["no_timely_screenshot"] += 1
            continue
        element = (found or {}).get("data", {}).get("element")
        if not element:
            why["no_element"] += 1
            continue
        source = session_dir / frame["data"]["file"]
        if not source.is_file():
            why["screenshot_missing"] += 1
            continue
        bounds, scale = frame["data"]["bounds"], frame["data"]["scale"]
        width, height = frame["data"]["width"], frame["data"]["height"]
        to_image = lambda x, y: (round((x - bounds[0]) * scale, 1), round((y - bounds[1]) * scale, 1))  # noqa: E731
        cx, cy = to_image(click["data"]["x"], click["data"]["y"])
        b = element["bounds"]
        x0, y0 = to_image(b[0], b[1])
        x1, y1 = to_image(b[2], b[3])
        box = [max(0, x0), max(0, y0), min(width, x1), min(height, y1)]
        if not (0 <= cx < width and 0 <= cy < height) or box[2] <= box[0] or box[3] <= box[1]:
            why["outside_screenshot"] += 1
            continue
        if not (box[0] - 2 <= cx <= box[2] + 2 and box[1] - 2 <= cy <= box[3] + 2):
            why["box_misses_click"] += 1
            continue
        share = (box[2] - box[0]) * (box[3] - box[1]) / (width * height)
        specific = bool(element["name"].strip()) and element["role"] not in GENERIC_ROLES and share < 0.05
        name = f"{session_dir.name}_{click['seq']:07d}.jpg"
        (out / "grounding" / "images").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, out / "grounding" / "images" / name)
        rows.append({
            "id": f"{session_dir.name}:{click['seq']}", "image": f"images/{name}", "image_size": [width, height],
            "click": [cx, cy], "button": click["data"]["button"], "box": box, "role": element["role"],
            "name": element["name"], "ancestors": element.get("ancestors", []), "app": click["app"]["exe"],
            "site": site_at.get(click["event_id"]), "box_share_of_image": round(share, 5),
            "specific_target": specific, "screenshot_lag_ms": round((frame["ts_mono_us"] - click["ts_mono_us"]) / 1000, 1),
        })
        why["kept"] += 1
    return rows, why


def _actions(session_dir: Path, events: list[dict], out: Path) -> dict:
    mouse = [m for part in sorted(session_dir.glob("mouse-*.jsonl")) for _, m in read_jsonl(part) if m]
    stats = Counter()
    for index_path in sorted((session_dir / "video").glob("seg-*.json")):
        info = json.loads(index_path.read_text(encoding="utf-8"))
        stamps = info["frame_ts_mono_us"]
        if len(stamps) < 2:
            continue
        start, end, bounds, scale = stamps[0], stamps[-1], info["bounds"], info["scale"]

        def place(t, x=None, y=None):
            row = {"t_us": t - start, "frame": max(0, bisect.bisect_right(stamps, t) - 1)}
            if x is not None:
                row["x"], row["y"] = round((x - bounds[0]) * scale, 1), round((y - bounds[1]) * scale, 1)
                row["on_screen"] = 0 <= row["x"] < info["width"] and 0 <= row["y"] < info["height"]
            return row

        rows = []
        for e in events:
            t = e["ts_mono_us"]
            if not start <= t <= end or e["source"] == "system":
                continue
            d = e["data"]
            if e["type"] in ("key_down", "key_up"):
                rows.append({**place(t), "type": e["type"], "key": d["key"], "mods": d.get("mods", []),
                             "repeat": bool(d.get("repeat")), "source": e["source"]})
            elif e["type"] in ("mouse_down", "mouse_up"):
                rows.append({**place(t, d["x"], d["y"]), "type": e["type"], "button": d["button"], "source": e["source"]})
            elif e["type"] == "scroll":
                rows.append({**place(t, d["x"], d["y"]), "type": "scroll", "dx": d["dx"], "dy": d["dy"], "source": e["source"]})
            elif e["type"] == "touchpad_gesture":
                rows.append({**place(t), "type": "touchpad_gesture", "kind": d["kind"], "contacts": d["contacts"],
                             "dx": d["dx"], "dy": d["dy"], "duration_ms": d["duration_ms"], "source": e["source"]})
            elif e["type"] == "text_input":
                rows.append({**place(t), "type": "text_input", "text": d["text"], "chars": d["chars"], "source": e["source"]})
        for m in mouse:
            if start <= m["ts_mono_us"] <= end:
                rows.append({**place(m["ts_mono_us"], m["x"], m["y"]), "type": "mouse_move", "source": m["source"]})
        rows.sort(key=lambda r: r["t_us"])
        header = {"video": f"../../../sessions/{session_dir.parent.name}/{session_dir.name}/{info['file']}",
                  "session_id": session_dir.name, "segment": info["file"], "width": info["width"],
                  "height": info["height"], "frames": len(stamps), "duration_s": round((end - start) / 1e6, 2),
                  "frame_times_us": [s - start for s in stamps], "actions": len(rows)}
        _write_jsonl(out / "actions" / f"{session_dir.name}_{index_path.stem}.jsonl", [header] + rows)
        stats["segments"] += 1
        stats["frames"] += len(stamps)
        stats["video_seconds"] += (end - start) / 1e6
        stats["actions"] += len(rows)
        stats["non_pointer_actions"] += sum(1 for r in rows if r["type"] != "mouse_move")
    return dict(stats)


def _video_ref(session_dir: Path, t: int) -> dict | None:
    for index_path in sorted((session_dir / "video").glob("seg-*.json")):
        info = json.loads(index_path.read_text(encoding="utf-8"))
        if info["start_mono_us"] <= t <= info["end_mono_us"]:
            return {"segment": info["file"], "offset_s": round((t - info["start_mono_us"]) / 1e6, 2)}
    return None


def _brief(e: dict) -> dict:
    d = e["data"]
    row = {"seq": e["seq"], "t_us": e["ts_mono_us"], "type": e["type"], "app": e["app"]["exe"]}
    for key in ("key", "mods", "button", "x", "y", "dx", "dy", "combo", "name", "domain", "reason", "state",
                "kind", "contacts", "text", "answer"):
        if key in d:
            row[key] = d[key]
    if e["type"] == "element" and d.get("element"):
        row["role"], row["element"] = d["element"]["role"], d["element"]["name"]
    return row


def export_benchmark(root: Path) -> dict:
    """Build the four sets from every closed session. Returns the summary that is also written."""
    out = root / "exports" / ("benchmark-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
    out.mkdir(parents=True)
    grounding, recovery, tasks = [], [], []
    why_total, actions_total, sessions_used, recorded_s = Counter(), Counter(), 0, 0.0
    for manifest in list_sessions(root):
        if manifest.get("open"):
            continue
        session_dir = Path(manifest["path"])
        events = session_events(session_dir)
        if len(events) < 10:
            continue
        sessions_used += 1
        ordered = sorted(events, key=lambda e: (e["ts_mono_us"], e["seq"]))
        recorded_s += (ordered[-1]["ts_mono_us"] - ordered[0]["ts_mono_us"]) / 1e6
        rows, why = _grounding(session_dir, events, out)
        grounding += rows
        why_total.update(why)
        actions_total.update(_actions(session_dir, events, out))
        times = [e["ts_mono_us"] for e in ordered]
        shown = [e for e in ordered if e["type"] in ("key_down", "mouse_down", "scroll", "shortcut", "app_focus",
                                                      "url_change", "element", "privacy", "touchpad_gesture",
                                                      "text_input", "intent_prompt")]
        shown_t = [e["ts_mono_us"] for e in shown]
        described = {l["start_seq"]: l["data"] for l in read_labels(root, session_dir.name)
                     if l.get("type") == "task_description"}
        for label in label_events(events):
            if label["type"] == "correction":
                lo = bisect.bisect_left(shown_t, label["start_mono_us"] - CONTEXT_BEFORE_US)
                mid_a = bisect.bisect_left(shown_t, label["start_mono_us"])
                mid_b = bisect.bisect_right(shown_t, label["end_mono_us"])
                hi = bisect.bisect_right(shown_t, label["end_mono_us"] + CONTEXT_AFTER_US)
                recovery.append({
                    "id": f"{session_dir.name}:{label['start_seq']}", "session_id": session_dir.name,
                    "signal": label["data"]["signal"], "count": label["data"].get("count", 1),
                    "app": label["data"].get("app"), "confidence": label["confidence"],
                    "start_us": label["start_mono_us"], "end_us": label["end_mono_us"],
                    "video": _video_ref(session_dir, label["start_mono_us"]),
                    "before": [_brief(e) for e in shown[lo:mid_a]],
                    "correction": [_brief(e) for e in shown[mid_a:mid_b]],
                    "after": [_brief(e) for e in shown[mid_b:hi]],
                })
            elif label["type"] in ("task", "activity_segment"):
                tasks.append({
                    "id": f"{session_dir.name}:{label['start_seq']}", "session_id": session_dir.name,
                    "kind": "user_marked_task" if label["type"] == "task" else "activity_segment",
                    "start_us": label["start_mono_us"], "end_us": label["end_mono_us"],
                    "seconds": round((label["end_mono_us"] - label["start_mono_us"]) / 1e6, 1),
                    "events": bisect.bisect_right(times, label["end_mono_us"]) - bisect.bisect_left(times, label["start_mono_us"]),
                    "video": _video_ref(session_dir, label["start_mono_us"]), **label["data"],
                    "model_description": described.get(label["start_seq"]),
                })
    _write_jsonl(out / "grounding" / "samples.jsonl", grounding)
    _write_jsonl(out / "recovery" / "episodes.jsonl", recovery)
    _write_jsonl(out / "tasks" / "candidates.jsonl", tasks)

    specific = [g for g in grounding if g["specific_target"]]
    summary = {
        "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "sessions_used": sessions_used,
        "recorded_minutes": round(recorded_s / 60, 1),
        "grounding": {
            "samples": len(grounding), "specific_targets": len(specific),
            "clicks_considered": sum(why_total.values()), "outcomes": dict(why_total),
            "by_app": dict(Counter(g["app"] for g in grounding).most_common()),
            "specific_by_app": dict(Counter(g["app"] for g in specific).most_common()),
            "roles": dict(Counter(g["role"] for g in grounding).most_common()),
        },
        "actions": {**{k: (round(v, 1) if isinstance(v, float) else v) for k, v in actions_total.items()},
                    "video_minutes": round(actions_total.get("video_seconds", 0) / 60, 1)},
        "recovery": {"episodes": len(recovery), "by_signal": dict(Counter(r["signal"] for r in recovery).most_common())},
        "tasks": {"candidates": len(tasks), "user_marked": sum(1 for t in tasks if t["kind"] == "user_marked_task"),
                  "with_stated_intent": sum(1 for t in tasks if t.get("stated_intents")),
                  "with_model_description": sum(1 for t in tasks if t.get("model_description")),
                  "multi_app": sum(1 for t in tasks if t.get("distinct_apps", 0) >= 2),
                  "median_seconds": sorted(t["seconds"] for t in tasks)[len(tasks) // 2] if tasks else None},
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (out / "README.md").write_text(__doc__.strip() + "\n\nSee summary.json for counts.\n", encoding="utf-8")
    summary["path"] = str(out)
    return summary
