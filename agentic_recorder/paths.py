"""Where data lives: a new folder inside the user's Documents."""

from __future__ import annotations

import os
import sys
from pathlib import Path

DATA_FOLDER_NAME = "AgenticData"


def documents_dir() -> Path:
    """The user's Documents folder, as the operating system resolves it."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [
                ("d1", wintypes.DWORD),
                ("d2", wintypes.WORD),
                ("d3", wintypes.WORD),
                ("d4", ctypes.c_ubyte * 8),
            ]

        # FOLDERID_Documents {FDD39AD0-238F-46AF-ADB4-6C85480369C7}
        folder_id = GUID(
            0xFDD39AD0, 0x238F, 0x46AF,
            (ctypes.c_ubyte * 8)(0xAD, 0xB4, 0x6C, 0x85, 0x48, 0x03, 0x69, 0xC7),
        )
        out = ctypes.c_wchar_p()
        shell32 = ctypes.WinDLL("shell32")
        ole32 = ctypes.WinDLL("ole32")
        shell32.SHGetKnownFolderPath.argtypes = [
            ctypes.POINTER(GUID), wintypes.DWORD, wintypes.HANDLE,
            ctypes.POINTER(ctypes.c_wchar_p),
        ]
        ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        hr = shell32.SHGetKnownFolderPath(ctypes.byref(folder_id), 0, None, ctypes.byref(out))
        if hr == 0 and out.value:
            path = Path(out.value)
            ole32.CoTaskMemFree(ctypes.cast(out, ctypes.c_void_p))
            return path
    return Path.home() / "Documents"


def data_dir() -> Path:
    """Root of all recorded data. AGENTIC_DATA_DIR overrides it (used by tests)."""
    override = os.environ.get("AGENTIC_DATA_DIR")
    if override:
        return Path(override)
    return documents_dir() / DATA_FOLDER_NAME


def cloud_sync_warning(path: Path) -> str | None:
    """Return a warning if `path` sits inside a folder that syncs to the cloud."""
    resolved = str(path.resolve()).lower()
    for var in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        root = os.environ.get(var)
        if root and resolved.startswith(str(Path(root).resolve()).lower()):
            return f"Data folder is inside OneDrive ({root}); recordings would sync to the cloud."
    if sys.platform == "darwin":
        cloud_docs = Path.home() / "Library" / "Mobile Documents"
        if cloud_docs.exists() and resolved.startswith(str(cloud_docs).lower()):
            return "Data folder is inside iCloud Drive; recordings would sync to the cloud."
    return None


def ensure_layout(root: Path) -> None:
    for sub in ("sessions", "labels", "health", "exports", "logs"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    readme = root / "README.txt"
    if not readme.exists():
        readme.write_text(
            "This folder is written by Agentic Recorder.\n\n"
            "It contains a record of computer use on this device: keyboard and mouse\n"
            "events, the application in use, interface elements and screenshots.\n"
            "Treat it as sensitive.\n\n"
            "  sessions/   one folder per recording session (events-*.jsonl, frames/)\n"
            "  labels/     labels added later; raw data is never edited\n"
            "  health/     recorder heartbeat and runtime status\n"
            "  exports/    Parquet exports for analysis\n"
            "  logs/       recorder log\n"
            "  config.json capture settings and the block list\n"
            "  device.json device and user identifiers\n\n"
            "Pause, resume or stop from the tray icon, or run:\n"
            "  agentic-recorder pause | resume | stop\n"
            "Delete a session by deleting its folder under sessions/.\n",
            encoding="utf-8",
        )
