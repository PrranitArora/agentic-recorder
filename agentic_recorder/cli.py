"""Command line for the recorder. Run `agentic-recorder --help`."""

from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

from . import __version__
from .launch import is_frozen, install_dir, self_command
from .paths import cloud_sync_warning, data_dir, ensure_layout


def _say(*parts) -> None:
    """print() that survives running without a console (pythonw)."""
    if sys.stdout is not None:
        try:
            print(*parts)
        except (OSError, UnicodeEncodeError):
            print(*(str(p).encode("ascii", "replace").decode() for p in parts))


def _setup_logging(root: Path) -> None:
    handlers: list[logging.Handler] = [
        logging.handlers.RotatingFileHandler(root / "logs" / "recorder.log", maxBytes=2_000_000,
                                             backupCount=3, encoding="utf-8")
    ]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(threadName)s %(message)s")


def _runtime(root: Path) -> dict | None:
    """Details of the running recorder, or None if it is not running."""
    try:
        info = json.loads((root / "health" / "runtime.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    try:
        import psutil

        proc = psutil.Process(info["pid"])
        command = " ".join(proc.cmdline()).lower()
        if not any(name in command for name in ("agentic_recorder", "agenticrecorder", "agentic-recorder")):
            return None
    except Exception:
        return None
    return info


def _api(info: dict, path: str, payload: dict | None = None, timeout: float = 10) -> dict:
    url = f"http://127.0.0.1:{info['port']}{path}"
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(url, data=data, headers={
        "X-Recorder-Token": info["token"], "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _need_running(root: Path) -> dict:
    info = _runtime(root)
    if info is None:
        _say("The recorder is not running. Start it with: agentic-recorder start")
        raise SystemExit(1)
    return info


# ------------------------------------------------------------------ commands
def cmd_run(args) -> int:
    root = data_dir()
    ensure_layout(root)
    if _runtime(root) is not None:
        _say("The recorder is already running.")
        return 1
    _setup_logging(root)
    log = logging.getLogger("agentic_recorder")
    try:
        return _run(args, root, log)
    except Exception:
        # In the background there is no console, so the log is the only place this can go.
        log.exception("recorder crashed")
        raise


def _run(args, root: Path, log: logging.Logger) -> int:
    warning = cloud_sync_warning(root)
    if warning:
        log.warning(warning)

    from .core import Recorder
    from .storage import atomic_write_json

    recorder = Recorder(root)
    recorder.start()

    if not args.no_server:
        from .server import start_server

        port, token = start_server(root, recorder, recorder.config["server"]["port"])
        recorder.server_port, recorder.server_token = port, token
        log.info("dashboard at http://127.0.0.1:%d/?token=%s", port, token)
    atomic_write_json(root / "health" / "runtime.json", {
        "pid": os.getpid(), "port": recorder.server_port, "token": recorder.server_token,
        "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "version": __version__,
    })

    def _stop(*_):
        recorder.quit_event.set()

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            try:
                signal.signal(getattr(signal, name), _stop)
            except (ValueError, OSError):
                pass

    deadline = time.monotonic() + args.seconds if args.seconds else None
    tray = None
    if not args.no_tray:
        try:
            from .tray import Tray

            tray = Tray(recorder)
            tray.start()
        except Exception as exc:
            log.warning("tray icon unavailable: %r", exc)
    try:
        while not recorder.quit_event.wait(0.5):
            if deadline and time.monotonic() >= deadline:
                break
    except KeyboardInterrupt:
        pass
    recorder.stop("stop")
    if tray:
        tray.stop()
    try:
        (root / "health" / "runtime.json").unlink()
    except OSError:
        pass
    return 0


def cmd_start(args) -> int:
    root = data_dir()
    ensure_layout(root)
    if _runtime(root) is not None:
        _say("The recorder is already running.")
        return 0
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    subprocess.Popen(self_command("run"), creationflags=flags, close_fds=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     cwd=str(Path.home()))
    for _ in range(40):
        time.sleep(0.25)
        info = _runtime(root)
        if info and info.get("port"):
            _say(f"Recorder started (pid {info['pid']}).")
            _say(f"Data folder: {root}")
            _say(f"Dashboard:   http://127.0.0.1:{info['port']}/?token={info['token']}")
            return 0
    _say(f"The recorder did not start. See {root / 'logs' / 'recorder.log'}")
    return 1


def cmd_open(args) -> int:
    """Start the recorder if it is not running, then open the dashboard. What the desktop shortcut runs."""
    root = data_dir()
    if _runtime(root) is None:
        code = cmd_start(args)
        if code:
            return code
    info = _runtime(root)
    if info and info.get("port"):
        webbrowser.open(f"http://127.0.0.1:{info['port']}/?token={info['token']}")
    return 0


def cmd_shortcut(_args) -> int:
    from .host import get_platform

    root = data_dir()
    ensure_layout(root)
    _say("Created", get_platform().create_desktop_shortcut(root))
    return 0


def cmd_prompt(args) -> int:
    """Show the intent prompt and write the answer to a file. Run by the recorder, not by people."""
    from .prompt import ask

    answer = ask(args.timeout)
    Path(args.out).write_text(json.dumps(answer), encoding="utf-8")
    return 0


def cmd_register_install(_args) -> int:
    """List the installed app in Windows Settings. Run by the setup program."""
    from .host import get_platform

    if is_frozen():
        get_platform().register_installed_app(str(install_dir()), __version__)
    return 0


def cmd_uninstall(args) -> int:
    """Stop the recorder and remove what it added to Windows. Recorded data is left alone."""
    from .host import get_platform

    root = data_dir()
    info = _runtime(root)
    if info is not None:
        try:
            _api(info, "/api/control", {"action": "stop"})
        except (urllib.error.URLError, OSError, ValueError):
            pass
        for _ in range(40):
            time.sleep(0.25)
            if _runtime(root) is None:
                break
    platform = get_platform()
    platform.autostart_disable()
    removed = platform.remove_install_traces()
    _say("Stopped the recorder, removed start at login" + (", the desktop shortcut" if removed else "") + ".")
    _say(f"Your recordings are untouched in {root}. Delete that folder yourself if you want them gone.")
    if args.remove_files and is_frozen():
        # A program cannot delete its own folder while running, so hand that to a detached command.
        target = str(install_dir())
        subprocess.Popen(f'cmd /c ping -n 4 127.0.0.1 >nul & rmdir /s /q "{target}"', shell=True,
                         creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW,
                         cwd=os.path.expanduser("~"))
        _say(f"Removing {target}.")
    return 0


def cmd_stop(_args) -> int:
    root = data_dir()
    info = _need_running(root)
    try:
        _api(info, "/api/control", {"action": "stop"})
    except (urllib.error.URLError, OSError, ValueError):
        pass
    for _ in range(40):
        time.sleep(0.25)
        if _runtime(root) is None:
            _say("Recorder stopped.")
            return 0
    _say("The recorder did not stop in time.")
    return 1


def cmd_control(args) -> int:
    info = _need_running(data_dir())
    payload = {"action": args.command}
    if args.command == "mark":
        payload.update({"kind": args.kind, "note": args.note})
    if args.command == "ask":
        payload = {"action": "ask_intent"}
    if args.command == "delete-last":
        payload.update({"action": "delete_last", "minutes": args.minutes})
    _say(json.dumps(_api(info, "/api/control", payload), indent=2))
    return 0


def cmd_status(args) -> int:
    root = data_dir()
    info = _runtime(root)
    if info is not None:
        status = _api(info, "/api/status")
    else:
        try:
            status = json.loads((root / "health" / "heartbeat.json").read_text(encoding="utf-8"))
            status["state"] = "not running"
        except (OSError, ValueError):
            status = {"state": "not running", "data_dir": str(root)}
    if args.json:
        _say(json.dumps(status, indent=2))
        return 0
    _say(f"State:         {status.get('state')}")
    _say(f"Data folder:   {status.get('data_dir')}")
    if info:
        _say(f"Dashboard:     http://127.0.0.1:{info['port']}/?token={info['token']}")
    for label, key in (("Session", "session_id"), ("Session events", "session_events"),
                       ("Last event", "last_event_utc"), ("Application", "app"),
                       ("Input hooks OK", "hooks_ok"), ("Elements", "elements_available"),
                       ("Screenshots", "frames_saved")):
        if key in status:
            _say(f"{label + ':':<14} {status[key]}")
    for warning in status.get("warnings", []):
        _say(f"WARNING: {warning}")
    return 0


def cmd_dashboard(args) -> int:
    root = data_dir()
    info = _runtime(root)
    if info is None or not info.get("port"):
        return cmd_viewer(args)
    url = f"http://127.0.0.1:{info['port']}/?token={info['token']}"
    _say(url)
    if not args.no_browser:
        webbrowser.open(url)
    return 0


def cmd_viewer(args) -> int:
    """Serve the dashboard and replay viewer without recording."""
    from .server import start_server

    root = data_dir()
    ensure_layout(root)
    port, token = start_server(root, None, getattr(args, "port", None) or 8766)
    url = f"http://127.0.0.1:{port}/?token={token}"
    _say(f"Viewer (read-only) at {url}")
    _say("Press Ctrl+C to stop.")
    if not getattr(args, "no_browser", False):
        webbrowser.open(url)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        return 0


def cmd_verify(args) -> int:
    from .verify import find_sessions, format_report, verify_session

    sessions = find_sessions(data_dir(), args.session)
    if not sessions:
        _say("No matching session found.")
        return 1
    worst = 0
    reports = []
    for path in sessions:
        report = verify_session(path)
        reports.append(report)
        worst = max(worst, {"pass": 0, "warn": 0, "fail": 2}[report["status"]])
        if not args.json:
            _say(format_report(report))
    if args.json:
        _say(json.dumps(reports, indent=2))
    return worst


def cmd_selftest(args) -> int:
    from .selftest import run_selftest

    return run_selftest(data_dir(), _need_running(data_dir()), safe=not args.full, count=args.count)


def cmd_analyze(args) -> int:
    from .analysis import run_analysis

    return run_analysis(data_dir(), args.day, export=args.export)


def cmd_label(args) -> int:
    from .labels import label_session
    from .verify import find_sessions

    root = data_dir()
    sessions = find_sessions(root, args.session)
    if not sessions:
        _say("No matching session found.")
        return 1
    for path in sessions:
        out, labels = label_session(root, path)
        counts: dict = {}
        for label in labels:
            counts[label["type"]] = counts.get(label["type"], 0) + 1
        summary = ", ".join(f"{n} {kind}" for kind, n in sorted(counts.items())) or "no labels"
        _say(f"{path.name}: {summary} -> {out}")
    return 0


def cmd_upload(_args) -> int:
    from .config import load_config
    from .uploader import from_config

    root = data_dir()
    uploader = from_config(root, load_config(root))
    if uploader is None:
        _say("Upload is off. Set upload.enabled, upload.url and upload.token in config.json to turn it on.")
        return 1
    results = uploader.run_once()
    for result in results:
        _say(json.dumps(result))
    if not results:
        _say("Nothing to upload.")
    return 1 if uploader.last_error else 0


def cmd_ingest_server(args) -> int:
    from .ingest_server import serve

    serve(Path(args.dir), args.token, args.host, args.port)
    _say(f"Ingestion server on http://{args.host}:{args.port}, storing in {args.dir}. Press Ctrl+C to stop.")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        return 0


def cmd_benchmark(_args) -> int:
    from .benchmark import export_benchmark

    summary = export_benchmark(data_dir())
    _say(json.dumps(summary, indent=2))
    return 0


def cmd_describe(args) -> int:
    from .describe import describe_session
    from .verify import find_sessions

    root = data_dir()
    sessions = find_sessions(root, args.session)
    if not sessions:
        _say("No matching session found.")
        return 1
    for path in sessions:
        try:
            result = describe_session(root, path, send=args.send, limit=args.limit)
        except ImportError:
            _say("Sending needs the Anthropic SDK: pip install anthropic")
            return 1
        digests = result.pop("digests")
        if not args.send:
            _say(f"{path.name}: {result['segments']} stretch(es) of activity, {result['characters']} characters in all.")
            _say("Nothing has been sent. This is what --send would send for the first stretch:\n")
            _say(digests[0] if digests else "(nothing to describe)")
            _say("\nRun again with --send to send every digest to the Claude API and write the labels.")
        else:
            _say(json.dumps(result, indent=2))
    return 0


def cmd_sessions(_args) -> int:
    from .verify import list_sessions

    for s in list_sessions(data_dir()):
        _say(f"{s['session_id']:<22} {s['start_utc'][:19]}  {s.get('events_total', 0):>7} events  "
             f"{s.get('frames_total', 0):>5} frames  {'open' if s.get('open') else s.get('end_reason')}")
    return 0


def cmd_autostart(args) -> int:
    from .host import get_platform

    platform = get_platform()
    if args.action == "enable":
        _say("Will start at login with:", platform.autostart_enable())
    elif args.action == "disable":
        _say("Autostart removed." if platform.autostart_disable() else "Autostart was not enabled.")
    else:
        current = platform.autostart_enabled()
        _say(f"Autostart: {'enabled: ' + current if current else 'disabled'}")
    return 0


def cmd_where(_args) -> int:
    root = data_dir()
    _say(root)
    warning = cloud_sync_warning(root)
    if warning:
        _say("WARNING:", warning)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agentic-recorder", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("run", help="record in this process until stopped")
    p.add_argument("--no-tray", action="store_true")
    p.add_argument("--no-server", action="store_true")
    p.add_argument("--seconds", type=float, help="stop after this many seconds")
    p.set_defaults(func=cmd_run)

    sub.add_parser("start", help="start recording in the background").set_defaults(func=cmd_start)
    sub.add_parser("stop", help="stop the background recorder").set_defaults(func=cmd_stop)
    sub.add_parser("open", help="start the recorder if needed and open the dashboard").set_defaults(func=cmd_open)
    sub.add_parser("shortcut", help="put a shortcut on the desktop").set_defaults(func=cmd_shortcut)
    p = sub.add_parser("uninstall", help="stop the recorder and remove start at login and the shortcut")
    p.add_argument("--remove-files", action="store_true", help="also delete the installed program folder")
    p.set_defaults(func=cmd_uninstall)
    sub.add_parser("register-install").set_defaults(func=cmd_register_install)   # used by the setup program
    p = sub.add_parser("prompt")          # used by the recorder itself to show the intent prompt
    p.add_argument("timeout", type=float)
    p.add_argument("out")
    p.set_defaults(func=cmd_prompt)
    sub.add_parser("pause", help="pause recording").set_defaults(func=cmd_control)
    sub.add_parser("resume", help="resume recording").set_defaults(func=cmd_control)
    sub.add_parser("ask", help="show the 'what are you working on?' prompt now").set_defaults(func=cmd_control)

    p = sub.add_parser("mark", help="add a marker: task_start, task_end, mistake or note")
    p.add_argument("kind", choices=["task_start", "task_end", "mistake", "note"])
    p.add_argument("note", nargs="?")
    p.set_defaults(func=cmd_control)

    p = sub.add_parser("delete-last", help="delete the last N minutes of the current session")
    p.add_argument("minutes", type=float)
    p.set_defaults(func=cmd_control)

    p = sub.add_parser("status", help="show whether recording is healthy")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("dashboard", help="open the dashboard and replay viewer")
    p.add_argument("--no-browser", action="store_true")
    p.set_defaults(func=cmd_dashboard)

    p = sub.add_parser("viewer", help="serve the viewer without recording")
    p.add_argument("--port", type=int)
    p.add_argument("--no-browser", action="store_true")
    p.set_defaults(func=cmd_viewer)

    p = sub.add_parser("verify", help="check a session for capture errors")
    p.add_argument("session", nargs="?", default="latest", help="session ID, 'latest' or 'all'")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("selftest", help="inject known input and measure what was captured")
    p.add_argument("--full", action="store_true", help="also click inside a test window")
    p.add_argument("--count", type=int, default=50, help="number of key presses to inject")
    p.set_defaults(func=cmd_selftest)

    p = sub.add_parser("analyze", help="summarise recorded data with DuckDB")
    p.add_argument("--day", help="YYYY-MM-DD (UTC); default is every day")
    p.add_argument("--export", action="store_true", help="also write Parquet files to exports/")
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser("label", help="write rule-based labels for a session to labels/")
    p.add_argument("session", nargs="?", default="latest", help="session ID, 'latest' or 'all'")
    p.set_defaults(func=cmd_label)

    sub.add_parser("upload", help="upload finished sessions now (only if upload is configured)").set_defaults(func=cmd_upload)

    p = sub.add_parser("ingest-server", help="run the reference ingestion server that receives uploads")
    p.add_argument("--dir", required=True, help="folder to store received sessions in")
    p.add_argument("--token", required=True, help="shared secret that uploaders must present")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=9000)
    p.set_defaults(func=cmd_ingest_server)

    sub.add_parser("benchmark", help="build grounding, action, recovery and task sets from closed sessions"
                   ).set_defaults(func=cmd_benchmark)

    p = sub.add_parser("describe", help="write a goal and steps for each stretch of activity, using the Claude API")
    p.add_argument("session", nargs="?", default="latest", help="session ID, 'latest' or 'all'")
    p.add_argument("--send", action="store_true", help="actually send the digests; without this they are only shown")
    p.add_argument("--limit", type=int, help="describe at most this many stretches per session")
    p.set_defaults(func=cmd_describe)

    sub.add_parser("sessions", help="list recorded sessions").set_defaults(func=cmd_sessions)

    p = sub.add_parser("autostart", help="start the recorder at login")
    p.add_argument("action", choices=["enable", "disable", "status"])
    p.set_defaults(func=cmd_autostart)

    sub.add_parser("where", help="print the data folder").set_defaults(func=cmd_where)

    args = parser.parse_args(argv)
    return args.func(args) or 0
