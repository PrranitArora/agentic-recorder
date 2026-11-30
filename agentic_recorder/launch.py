"""How the recorder starts copies of itself, whether run from source or as an installed app.

From source the command is `python -m agentic_recorder ...`. Installed, there are
two programs side by side: `AgenticRecorder.exe` (no console window; used for
anything that runs in the background) and `agentic-recorder.exe` (the command line).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

WINDOWED_EXE = "AgenticRecorder.exe"
CONSOLE_EXE = "agentic-recorder.exe"


def is_frozen() -> bool:
    """True when running as the installed app, not from source."""
    return bool(getattr(sys, "frozen", False))


def install_dir() -> Path:
    return Path(sys.executable).resolve().parent


def self_command(*args: str, windowed: bool = True) -> list[str]:
    """The command line that runs this program with `args`."""
    if is_frozen():
        return [str(install_dir() / (WINDOWED_EXE if windowed else CONSOLE_EXE)), *args]
    exe = sys.executable
    if windowed and sys.platform == "win32" and exe.lower().endswith("python.exe"):
        candidate = exe[:-len("python.exe")] + "pythonw.exe"
        if os.path.exists(candidate):
            exe = candidate
    return [exe, "-m", "agentic_recorder", *args]
