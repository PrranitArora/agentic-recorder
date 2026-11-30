"""Key names, modifier tracking and shortcut recognition (Windows virtual-key codes)."""

from __future__ import annotations

import re

MODIFIER_VKS = {
    0x10: "shift", 0xA0: "shift", 0xA1: "shift",
    0x11: "ctrl", 0xA2: "ctrl", 0xA3: "ctrl",
    0x12: "alt", 0xA4: "alt", 0xA5: "alt",
    0x5B: "win", 0x5C: "win",
}

# Keys that never produce a character; always recorded by name.
NAMED_VKS = {
    0x08: "backspace", 0x09: "tab", 0x0D: "enter", 0x13: "pause", 0x14: "caps_lock",
    0x1B: "escape", 0x21: "page_up", 0x22: "page_down", 0x23: "end", 0x24: "home",
    0x25: "left", 0x26: "up", 0x27: "right", 0x28: "down", 0x2C: "print_screen",
    0x2D: "insert", 0x2E: "delete", 0x5D: "menu", 0x90: "num_lock", 0x91: "scroll_lock",
    0xAD: "volume_mute", 0xAE: "volume_down", 0xAF: "volume_up",
    0xB0: "media_next", 0xB1: "media_prev", 0xB2: "media_stop", 0xB3: "media_play_pause",
}
NAMED_VKS.update({0x70 + i: f"f{i + 1}" for i in range(24)})

_OEM = {
    0xBA: ";", 0xBB: "=", 0xBC: ",", 0xBD: "-", 0xBE: ".", 0xBF: "/", 0xC0: "`",
    0xDB: "[", 0xDC: "\\", 0xDD: "]", 0xDE: "'", 0x20: "space",
    0x6A: "numpad*", 0x6B: "numpad+", 0x6D: "numpad-", 0x6E: "numpad.", 0x6F: "numpad/",
}


def char_key_name(vk: int) -> str | None:
    """Name of a character-producing key, or None if `vk` is not one."""
    if 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A:
        return chr(vk).lower()
    if 0x60 <= vk <= 0x69:
        return f"numpad{vk - 0x60}"
    return _OEM.get(vk)


SHORTCUT_NAMES = {
    "ctrl+c": "copy", "ctrl+x": "cut", "ctrl+v": "paste", "ctrl+z": "undo", "ctrl+y": "redo",
    "ctrl+shift+z": "redo", "ctrl+s": "save", "ctrl+f": "find", "ctrl+a": "select_all",
    "ctrl+n": "new", "ctrl+o": "open", "ctrl+p": "print", "ctrl+t": "new_tab",
    "ctrl+w": "close_tab", "ctrl+shift+t": "reopen_tab", "ctrl+tab": "next_tab",
    "ctrl+shift+tab": "previous_tab", "ctrl+l": "address_bar", "ctrl+r": "refresh",
    "f5": "refresh", "alt+tab": "switch_app", "alt+shift+tab": "switch_app_back",
    "alt+f4": "close_window", "alt+left": "back", "alt+right": "forward",
    "win+d": "show_desktop", "win+e": "file_explorer", "win+tab": "task_view",
    "win+shift+s": "screenshot", "ctrl+shift+escape": "task_manager", "f2": "rename",
    "ctrl+backspace": "delete_word", "ctrl+enter": "submit",
}

MOD_ORDER = ("ctrl", "alt", "shift", "win")

BROWSERS = {"chrome.exe", "msedge.exe", "brave.exe", "firefox.exe", "opera.exe", "vivaldi.exe", "arc.exe"}
_HOST = re.compile(r"^(?:[a-z][a-z0-9+.-]*://)?(?:[^/@\s]+@)?((?:[a-z0-9-]+\.)+[a-z]{2,}|localhost)(?::\d+)?(?:[/?#]|$)", re.I)


def domain_of(address: str | None) -> str | None:
    """The host name in an address-bar string, or None if it is not an address.

    The address bar also holds whatever is being typed into it, so anything with
    a space, or that does not start with a host name, is rejected.
    """
    if not address or " " in address.strip():
        return None
    match = _HOST.match(address.strip())
    return match.group(1).lower() if match else None


def combo_string(mods: set[str], key: str) -> str:
    return "+".join([m for m in MOD_ORDER if m in mods] + [key])
