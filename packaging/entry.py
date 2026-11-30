"""Entry point of the packaged app (both AgenticRecorder.exe and agentic-recorder.exe)."""

import multiprocessing
import os
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()      # the input sensor runs as a child process
    from agentic_recorder.cli import main

    if len(sys.argv) == 1 and os.path.basename(sys.executable).lower() == "agenticrecorder.exe":
        sys.argv.append("open")           # double-clicking the app starts it and shows the dashboard
    sys.exit(main())
