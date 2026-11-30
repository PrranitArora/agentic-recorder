# PyInstaller build of the app: one folder holding two programs that share everything else.
#   AgenticRecorder.exe    no console window; runs the recorder, the prompt and the dashboard opener
#   agentic-recorder.exe   the command line
# Build with: python packaging/build.py

from PyInstaller.utils.hooks import collect_all

datas = [("../agentic_recorder/viewer", "agentic_recorder/viewer")]
binaries = []
hiddenimports = ["pystray._win32", "comtypes.stream", "PIL._tkinter_finder"]
for package in ("av", "dxcam"):
    package_datas, package_binaries, package_hidden = collect_all(package)
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_hidden

analysis = Analysis(
    ["entry.py"],
    pathex=[".."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    # Optional or development-only packages: `analyze` (DuckDB) and `describe --send`
    # (Anthropic SDK) are left out of the packaged app to keep it small.
    excludes=["duckdb", "anthropic", "pandas", "geopandas", "matplotlib", "scipy", "pytest", "IPython",
              "jedi", "notebook", "shapely", "pyproj", "pyogrio", "torch", "cv2", "setuptools", "pip"],
)
pyz = PYZ(analysis.pure)
windowed = EXE(pyz, analysis.scripts, [], exclude_binaries=True, name="AgenticRecorder",
               console=False, icon="recorder.ico")
console = EXE(pyz, analysis.scripts, [], exclude_binaries=True, name="agentic-recorder",
              console=True, icon="recorder.ico")
COLLECT(windowed, console, analysis.binaries, analysis.datas, name="AgenticRecorder")
