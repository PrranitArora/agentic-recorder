"""The "what are you working on?" prompt.

Runs as its own short-lived process: a small window in the corner that does not
take the keyboard away from what the user is doing. It prints one line of JSON
(the answer, or that it was skipped or ignored) and exits.

    python -m agentic_recorder.prompt [seconds_before_it_closes_itself]
"""

from __future__ import annotations

import json
import sys
import time

TITLE = "Agentic Recorder prompt"   # the recorder recognises this title and records nothing in it
QUESTION = "What are you working on right now?"


def ask(timeout_s: float = 25.0) -> dict:
    import tkinter as tk

    result = {"outcome": "timeout", "answer": None}
    started = time.monotonic()
    root = tk.Tk()
    root.withdraw()
    root.title(TITLE)
    root.attributes("-topmost", True)
    root.resizable(False, False)
    frame = tk.Frame(root, padx=12, pady=10)
    frame.pack()
    tk.Label(frame, text=QUESTION, anchor="w").pack(fill="x")
    tk.Label(frame, text="One line is enough. It is saved with your recording.", anchor="w", fg="#666666").pack(fill="x")
    entry = tk.Entry(frame, width=44)
    entry.pack(pady=(6, 8))
    buttons = tk.Frame(frame)
    buttons.pack(fill="x")
    touched = {"yes": False}

    def finish(outcome: str) -> None:
        text = entry.get().strip()
        if outcome == "answered" and not text:
            outcome = "skipped"
        result.update({"outcome": outcome, "answer": text[:300] if outcome == "answered" else None})
        root.destroy()

    tk.Button(buttons, text="Save", command=lambda: finish("answered")).pack(side="right")
    tk.Button(buttons, text="Skip", command=lambda: finish("skipped")).pack(side="right", padx=(0, 6))
    root.bind("<Return>", lambda _e: finish("answered"))
    root.bind("<Escape>", lambda _e: finish("skipped"))
    root.bind("<Key>", lambda _e: touched.__setitem__("yes", True))
    root.bind("<Button-1>", lambda _e: touched.__setitem__("yes", True))
    root.protocol("WM_DELETE_WINDOW", lambda: finish("skipped"))

    root.update_idletasks()
    width, height = root.winfo_reqwidth(), root.winfo_reqheight()
    x = root.winfo_screenwidth() - width - 24
    y = root.winfo_screenheight() - height - 80
    root.geometry(f"+{x}+{y}")
    if sys.platform == "win32":
        # Show without activating, so typing elsewhere carries on undisturbed.
        import ctypes

        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
        ctypes.windll.user32.ShowWindow(hwnd, 4)        # SW_SHOWNOACTIVATE
    else:
        root.deiconify()

    def tick() -> None:
        # Close itself if ignored; once the user has started answering, give them a minute more.
        limit = timeout_s + (60 if touched["yes"] else 0)
        if time.monotonic() - started > limit:
            finish("timeout")
        else:
            root.after(500, tick)

    root.after(500, tick)
    root.mainloop()
    result["response_ms"] = int((time.monotonic() - started) * 1000)
    return result


if __name__ == "__main__":
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 25.0
    answer = ask(seconds)
    if sys.stdout is not None:
        sys.stdout.write(json.dumps(answer) + "\n")
        sys.stdout.flush()
