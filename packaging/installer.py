"""Setup program for Agentic Recorder.

Shows what the software records and asks for agreement before installing
anything. Installs for the current user only (no administrator rights), into
%LOCALAPPDATA%\\Programs\\AgenticRecorder.

Unattended use:
    AgenticRecorderSetup.exe --silent --accept [--dir DIR] [--no-autostart] [--no-shortcut] [--no-start]
`--accept` states that the person whose computer this is has read and agreed to
what is recorded; a silent install refuses to run without it.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

APP_NAME = "Agentic Recorder"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
LOG = Path(tempfile.gettempdir()) / "AgenticRecorderSetup.log"

WHAT_IT_DOES = """Agentic Recorder records how you use this computer, to build data for training AI assistants.

WHAT IT RECORDS, while it is running:
  • The screen: video of the window you are using, and a picture at each click.
  • Every key press and mouse click, scroll and movement, and touchpad gestures.
    For letters, digits and symbols it records only THAT a key was pressed, not which one.
    Shortcuts (such as Ctrl+C) and keys such as Enter and Backspace are recorded by name.
  • Which application and window you are using, window titles, and the names of
    buttons and other controls you click.
  • Which website a browser is showing (the site name only, such as "example.com").
  • A short answer, if you choose to give one, when it occasionally asks what you are working on.

WHAT IT DOES NOT RECORD:
  • Passwords, or anything typed into a password field.
  • Anything while a password manager, mail, chat or video-call application is in front,
    on mail, chat, banking or sign-in web pages, or in private browsing windows.
  • Windows other than the one you are using.
These rules work from application names, site names and window titles. They can miss things:
a private page that looks ordinary to the software will be recorded.

WHERE IT GOES:
  • Everything is saved on this computer, in Documents\\AgenticData. It is not encrypted.
  • Nothing is sent anywhere unless you set up uploading yourself.

CONTROL:
  • A tray icon shows when it is recording. Pause from there, or press Ctrl+Alt+Shift+P.
  • "Delete the last 10 minutes" is in the tray menu. You can delete any recording from the folder.
  • Uninstall from Windows Settings > Apps. Your recordings stay until you delete them.

Only install this on a computer that is yours, or with the agreement of the person who uses it."""


def log(message: str) -> None:
    with open(LOG, "a", encoding="utf-8") as handle:
        handle.write(time.strftime("%H:%M:%S ") + message + "\n")


def payload() -> Path:
    return Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "payload.zip"


def default_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Programs" / "AgenticRecorder"


def run(command: list, timeout: float = 60) -> int:
    try:
        return subprocess.run([str(c) for c in command], timeout=timeout, creationflags=NO_WINDOW,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL).returncode
    except (OSError, subprocess.TimeoutExpired) as exc:
        log(f"command failed: {command[0]} {exc!r}")
        return -1


def install(target: Path, autostart: bool, shortcut: bool, start: bool, progress=lambda text: None) -> None:
    console, windowed = target / "agentic-recorder.exe", target / "AgenticRecorder.exe"
    log(f"installing to {target}")
    if console.exists():
        progress("Stopping the version that is already installed…")
        run([console, "stop"], timeout=30)
        time.sleep(1.5)
    progress("Copying files…")
    target.mkdir(parents=True, exist_ok=True)
    stale = target / "_internal"
    if stale.exists():
        shutil.rmtree(stale, ignore_errors=True)     # do not mix files from two versions
    with zipfile.ZipFile(payload()) as archive:
        archive.extractall(target)
    if not console.exists():
        raise OSError("the program files were not copied")
    progress("Finishing…")
    run([console, "register-install"])
    if shortcut:
        run([console, "shortcut"])
    if autostart:
        run([console, "autostart", "enable"])
    if start:
        subprocess.Popen([str(windowed), "open"], creationflags=NO_WINDOW, close_fds=True,
                         cwd=str(Path.home()))
    log("done")


def window(check_only: bool = False) -> int:
    import tkinter as tk
    from tkinter import messagebox, scrolledtext

    root = tk.Tk()
    root.title(f"{APP_NAME} Setup")
    root.geometry("760x640")
    root.minsize(640, 520)
    tk.Label(root, text=f"Install {APP_NAME}", font=("Segoe UI", 15, "bold"), anchor="w").pack(fill="x", padx=16, pady=(14, 2))
    tk.Label(root, text="Please read this before installing.", anchor="w").pack(fill="x", padx=16)
    text = scrolledtext.ScrolledText(root, wrap="word", font=("Segoe UI", 10), height=20)
    text.insert("1.0", WHAT_IT_DOES)
    text.configure(state="disabled")
    text.pack(fill="both", expand=True, padx=16, pady=10)

    agreed, autostart, shortcut = tk.BooleanVar(value=False), tk.BooleanVar(value=True), tk.BooleanVar(value=True)
    status = tk.StringVar(value=f"Installs to {default_dir()}")
    tk.Checkbutton(root, text="I have read this, this is my computer (or I have its user's agreement), and I agree to be recorded",
                   variable=agreed, command=lambda: button.configure(state="normal" if agreed.get() else "disabled"),
                   anchor="w").pack(fill="x", padx=16)
    tk.Checkbutton(root, text="Start recording whenever I sign in to Windows", variable=autostart, anchor="w").pack(fill="x", padx=16)
    tk.Checkbutton(root, text="Put a shortcut on the desktop", variable=shortcut, anchor="w").pack(fill="x", padx=16)
    bottom = tk.Frame(root)
    bottom.pack(fill="x", padx=16, pady=12)
    tk.Label(bottom, textvariable=status, anchor="w", fg="#555555").pack(side="left", fill="x", expand=True)

    def go() -> None:
        button.configure(state="disabled")
        cancel.configure(state="disabled")

        def progress(message: str) -> None:
            status.set(message)
            root.update()

        try:
            install(default_dir(), autostart.get(), shortcut.get(), True, progress)
        except Exception as exc:
            log(f"failed: {exc!r}")
            messagebox.showerror(f"{APP_NAME} Setup", f"Installation did not finish.\n\n{exc}\n\nDetails: {LOG}")
            root.destroy()
            return
        messagebox.showinfo(f"{APP_NAME} Setup",
                            f"{APP_NAME} is installed and recording has started.\n\n"
                            "Look for its icon near the clock: a red dot means it is recording. "
                            "Its dashboard is opening in your browser.")
        root.destroy()

    cancel = tk.Button(bottom, text="Cancel", width=10, command=root.destroy)
    cancel.pack(side="right")
    button = tk.Button(bottom, text="Install", width=12, state="disabled", command=go)
    button.pack(side="right", padx=(0, 8))
    if check_only:
        root.update()
        root.destroy()
        return 0
    root.mainloop()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="AgenticRecorderSetup")
    parser.add_argument("--silent", action="store_true")
    parser.add_argument("--accept", action="store_true")
    parser.add_argument("--dir")
    parser.add_argument("--no-autostart", action="store_true")
    parser.add_argument("--no-shortcut", action="store_true")
    parser.add_argument("--no-start", action="store_true")
    parser.add_argument("--self-check", action="store_true", help="build the window, check the files, install nothing")
    args = parser.parse_args()
    if args.self_check:
        with zipfile.ZipFile(payload()) as archive:
            names = archive.namelist()
        ok = "agentic-recorder.exe" in names and "AgenticRecorder.exe" in names
        window(check_only=True)
        log(f"self-check: payload has {len(names)} files, programs present: {ok}")
        return 0 if ok else 1
    if args.silent:
        if not args.accept:
            log("refused: --silent needs --accept")
            return 2
        try:
            install(Path(args.dir) if args.dir else default_dir(), not args.no_autostart,
                    not args.no_shortcut, not args.no_start)
        except Exception as exc:
            log(f"failed: {exc!r}")
            return 1
        return 0
    return window()


if __name__ == "__main__":
    sys.exit(main())
