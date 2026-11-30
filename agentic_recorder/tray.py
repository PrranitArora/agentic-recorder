"""Tray icon: always shows whether recording is on, with pause and delete one click away."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import webbrowser

from PIL import Image, ImageDraw

# Colour is never the only signal: the tooltip and first menu line say the state in words.
COLOURS = {
    "recording": (200, 40, 40),    # red dot: recording, as on a camera
    "idle": (200, 40, 40),
    "paused": (150, 150, 150),
    "blocked": (150, 150, 150),
    "locked": (150, 150, 150),
    "problem": (230, 150, 0),
    "stopped": (90, 90, 90),
}
LABELS = {
    "recording": "Recording", "idle": "Away: waiting for you, checking less often", "paused": "Paused",
    "blocked": "Not recording: a blocked application is in front",
    "locked": "Not recording: screen locked", "stopped": "Stopped",
}


def _icon(state: str, problem: bool) -> Image.Image:
    size = 64
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((6, 6, size - 6, size - 6), fill=(255, 255, 255, 255), outline=(60, 60, 60, 255), width=3)
    colour = COLOURS["problem" if problem else state]
    if state in ("paused", "blocked", "locked"):
        draw.rectangle((22, 20, 29, 44), fill=colour)   # pause bars
        draw.rectangle((35, 20, 42, 44), fill=colour)
    else:
        draw.ellipse((18, 18, size - 18, size - 18), fill=colour)
    return image


class Tray:
    def __init__(self, recorder) -> None:
        import pystray

        self._pystray = pystray
        self.recorder = recorder
        self._shown = None
        self.icon = pystray.Icon("agentic-recorder", _icon("recording", False), "Agentic Recorder",
                                 menu=self._menu())
        self._stop = threading.Event()

    def _menu(self):
        pystray = self._pystray
        item = pystray.MenuItem
        recorder = self.recorder
        return pystray.Menu(
            item(lambda _i: LABELS.get(recorder.state(), recorder.state()), None, enabled=False),
            pystray.Menu.SEPARATOR,
            item(lambda _i: "Resume recording" if recorder.paused else "Pause recording", self._toggle),
            item("Open dashboard and replay", self._dashboard),
            item("Open data folder", self._folder),
            pystray.Menu.SEPARATOR,
            item("Delete the last 10 minutes", lambda: recorder.delete_last(10)),
            pystray.Menu.SEPARATOR,
            item("Quit recorder", lambda: recorder.quit_event.set()),
        )

    def _toggle(self) -> None:
        if self.recorder.paused:
            self.recorder.resume("tray")
        else:
            self.recorder.pause("tray")
        self._refresh()

    def _dashboard(self) -> None:
        if self.recorder.server_port:
            webbrowser.open(f"http://127.0.0.1:{self.recorder.server_port}/?token={self.recorder.server_token}")

    def _folder(self) -> None:
        path = str(self.recorder.root)
        if sys.platform == "win32":
            os.startfile(path)  # noqa: S606 - opens the user's own data folder
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])

    def _refresh(self) -> None:
        state = self.recorder.state()
        problem = bool(self.recorder.warnings()) and state in ("recording", "idle")
        key = (state, problem)
        if key != self._shown:
            self._shown = key
            self.icon.icon = _icon(state, problem)
            title = "Agentic Recorder: " + LABELS.get(state, state)
            if problem:
                title += " (needs attention)"
            self.icon.title = title[:120]
            self.icon.update_menu()

    def _watch(self) -> None:
        while not self._stop.wait(5.0 if self.recorder.away else 1.0):
            try:
                self._refresh()
            except Exception:
                pass

    def start(self) -> None:
        self.icon.run_detached()
        threading.Thread(target=self._watch, name="tray", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        try:
            self.icon.stop()
        except Exception:
            pass
