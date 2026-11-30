"""On-device redaction of typed text, applied before anything is written to disk.

This is a safety net, not a guarantee: it removes the common shapes of personal
and secret data (addresses, long numbers, keys, anything labelled as a password).
Free text can still contain private things no pattern recognises, which is why
text capture is off unless an application or site is listed for it.
"""

from __future__ import annotations

import re

_RULES: list[tuple[str, re.Pattern, str]] = [
    # "password: hunter2", "api key = abc": keep the label, drop the value.
    ("labelled_secret", re.compile(
        r"(?i)\b(pass(?:word|code|phrase)?|pwd|secret|token|api[ _-]?key|pin)(\s*(?:is|[:=])\s*)(\S+)"), r"\1\2[secret]"),
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[email]"),
    # Known key formats, then any long run mixing letters and digits.
    ("secret", re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,})"), "[secret]"),
    ("secret", re.compile(r"\b(?=[A-Za-z0-9_\-+/=]{24,}\b)(?=[A-Za-z_\-+/=]*\d)(?=[\d_\-+/=]*[A-Za-z])[A-Za-z0-9_\-+/=]{24,}"), "[secret]"),
    # Card, account, phone and ID numbers: seven or more digits, allowing spaces, dots and dashes.
    ("number", re.compile(r"(?<![\w.])\+?\d(?:[ .\-]?\d){6,}(?![\w])"), "[number]"),
]


def redact(text: str) -> tuple[str, dict[str, int]]:
    """Return the text with sensitive shapes replaced, and how many of each were found."""
    counts: dict[str, int] = {}
    for name, pattern, replacement in _RULES:
        text, n = pattern.subn(replacement, text)
        if n:
            counts[name] = counts.get(name, 0) + n
    return text, counts
