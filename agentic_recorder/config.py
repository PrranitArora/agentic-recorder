"""Settings and device identity, stored as JSON in the data folder."""

from __future__ import annotations

import copy
import json
import secrets
from pathlib import Path

DEFAULT_CONFIG: dict = {
    "capture": {
        # Mouse movement is sampled down to this rate; clicks are never dropped.
        "mouse_move_hz": 30,
        # Seconds between periodic screenshots while the user is active.
        "frame_interval_s": 3.0,
        "frame_on_click": True,
        # A second screenshot this long after a click shows its effect. 0 disables.
        "frame_after_click_ms": 600,
        "frame_max_width": 1920,
        "frame_quality": 70,
        # What a screenshot covers:
        #   "active_window"  only the window in use (default; other windows are never captured)
        #   "active_monitor" the whole monitor that window is on
        #   "all"            every monitor
        # Wider scopes show more context but also whatever else is on screen.
        "frame_scope": "active_window",
        "elements": True,
        # Record which site a browser shows: the host name only, unless full_url is on.
        "browser_domain": True,
        "full_url": False,
        "clipboard": True,
        # Two-finger scrolling, pinching and swipes, read from the touchpad itself.
        "touchpad": True,
        # Typed characters are off by default; key events then say only that a
        # character key was pressed. Shortcuts and non-character keys are kept.
        "text": False,
        # Typed text can instead be captured only in chosen places. It is collected per
        # field, redacted on this machine (emails, long numbers, keys, anything labelled
        # as a password) and written as `text_input` events; the key events stay masked.
        "text_apps": [],      # executable names, for example "notepad.exe"
        "text_sites": [],     # host names, for example "claude.ai"
    },
    "video": {
        # Continuous screen video. When it is on, periodic screenshots are off;
        # a screenshot is still taken at each click.
        "enabled": True,
        "fps": 10,
        # Rate while the screen changes with no keyboard or mouse input (a video playing, a spinner).
        "idle_fps": 2,
        "segment_s": 300,
        "max_width": 1920,
        "keyframe_s": 10,
        "crf": 26,
        "preset": "veryfast",
    },
    "session": {
        "idle_threshold_s": 60,
        # A session ends after this much idle time and a new one starts on return.
        "session_idle_timeout_s": 300,
        "rotate_mb": 50,
        "rotate_minutes": 60,
        "heartbeat_s": 5,
        # Away mode: once you have been idle for idle_threshold_s, or the screen is locked,
        # nothing is captured and every check the recorder makes slows down. It returns to
        # full speed on your first key press, mouse movement or touchpad touch.
        "away_mode": True,
        "away_tick_s": 2.0,         # housekeeping checks, instead of every half second
        "away_heartbeat_s": 60,     # heartbeat, instead of every 5 seconds
    },
    "storage": {
        # When the data folder exceeds this, screenshots stop and health turns red.
        # Nothing is deleted automatically.
        "max_gb": 8.0,
        # Screenshots also stop when the disk has less free space than this.
        "min_free_gb": 2.0,
        # When the folder is nearly full, delete the oldest sessions that have been
        # uploaded and confirmed by the server. Sessions that were never uploaded are kept.
        "prune_uploaded": True,
    },
    "privacy": {
        # Matched against the executable name, case-insensitive.
        "blocked_apps": [
            "1password.exe", "keepass.exe", "keepassxc.exe", "bitwarden.exe",
            "lastpass.exe", "dashlane.exe",
            "outlook.exe", "olk.exe", "hxoutlook.exe", "thunderbird.exe",
            "teams.exe", "ms-teams.exe", "slack.exe", "discord.exe",
            "whatsapp.exe", "telegram.exe", "signal.exe", "zoom.exe",
            "skype.exe", "messenger.exe", "wechat.exe", "line.exe",
        ],
        # "blocklist": record everything except what is blocked below (default).
        # "allowlist": record only the applications in allowed_apps (and, in browsers,
        #              only the sites in allowed_sites if that list is not empty).
        "mode": "blocklist",
        "allowed_apps": [],
        "allowed_sites": [],
        # Sites never recorded, matched against the host name in the browser's address
        # bar; "example.com" also covers "www.example.com". More reliable than titles.
        "blocked_sites": [
            "mail.google.com", "outlook.live.com", "outlook.office.com", "outlook.office365.com",
            "mail.yahoo.com", "mail.proton.me", "web.whatsapp.com", "web.telegram.org",
            "messenger.com", "app.slack.com", "teams.microsoft.com", "discord.com",
            "accounts.google.com", "login.microsoftonline.com", "login.live.com", "paypal.com",
        ],
        # Matched against the window title, case-insensitive substring.
        "blocked_title_patterns": [
            "inprivate", "incognito", "private browsing",
            "inbox", "mail", "outlook",
            "whatsapp", "messenger", "telegram", "signal", "messages", "google chat",
            "bank", "sign in", "log in", "login", "password",
        ],
    },
    "hotkeys": {
        # Ctrl+Alt+Shift plus this key.
        "pause_toggle": "P",
        "task_start": "S",
        "task_end": "E",
        "mistake": "X",
    },
    "server": {"port": 8765},
    "intent_prompt": {
        # Now and then, shortly after a switch of application, ask "What are you working
        # on right now?" in a small corner window. The answer labels the work around it.
        "enabled": True,
        "interval_min": 30,     # never more often than this
        "timeout_s": 25,        # closes itself if ignored
    },
    "upload": {
        # Off by default: nothing leaves this machine unless all three are set.
        "enabled": False,
        "url": "",
        "token": "",
        "interval_s": 60,
    },
}


def _merge(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config(root: Path) -> dict:
    """Read config.json, filling in defaults; write it on first run."""
    path = root / "config.json"
    if path.exists():
        try:
            return _merge(DEFAULT_CONFIG, json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return copy.deepcopy(DEFAULT_CONFIG)
    path.write_text(json.dumps(DEFAULT_CONFIG, indent=2), encoding="utf-8")
    return copy.deepcopy(DEFAULT_CONFIG)


def load_device(root: Path, profile: dict) -> dict:
    """Read device.json, creating stable pseudonymous IDs on first run."""
    path = root / "device.json"
    device: dict = {}
    if path.exists():
        try:
            device = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            device = {}
    device.setdefault("device_id", "d_" + secrets.token_hex(4))
    device.setdefault("user_id", "u_" + secrets.token_hex(4))
    device.update(profile)
    path.write_text(json.dumps(device, indent=2), encoding="utf-8")
    return device
