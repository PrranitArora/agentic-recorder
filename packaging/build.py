"""Build the Windows release: the packaged app, a portable zip and the setup program.

    python -m pip install pyinstaller
    python packaging/build.py

Output, in packaging/dist/:
    AgenticRecorderSetup-<version>.exe      what people download and run
    AgenticRecorder-<version>-portable.zip  the same app as a folder, no installer
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from agentic_recorder import __version__  # noqa: E402
from agentic_recorder.tray import _icon  # noqa: E402


def pyinstaller(*args: str) -> None:
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
                    "--distpath", str(HERE / "dist"), "--workpath", str(HERE / "build"), *args],
                   cwd=HERE, check=True)


def main() -> None:
    _icon("recording", False).save(HERE / "recorder.ico", format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (256, 256)])
    pyinstaller("agentic_recorder.spec")
    app = HERE / "dist" / "AgenticRecorder"

    portable = HERE / "dist" / f"AgenticRecorder-{__version__}-portable.zip"
    payload = HERE / "build" / "payload.zip"
    with zipfile.ZipFile(payload, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(app.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(app).as_posix())
    shutil.copyfile(payload, portable)

    pyinstaller("--onefile", "--noconsole", "--name", f"AgenticRecorderSetup-{__version__}",
                "--icon", str(HERE / "recorder.ico"), "--add-data", f"{payload};.",
                "--specpath", str(HERE / "build"), "installer.py")
    for path in sorted((HERE / "dist").glob("*.*")):
        print(f"{path.name}: {path.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
