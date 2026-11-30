# Agentic Recorder

A background recorder of computer use for Windows. It logs keyboard and mouse events, the application and window in use, the interface element under each click, screenshots and continuous screen video, and writes them to a new folder in Documents. A local web page shows whether recording is healthy and replays any session.

The event format is described under "Where the data goes" below.

## Install on Windows (no Python needed)

1. Download `AgenticRecorderSetup-<version>.exe` from the repository's Releases page.
2. Run it. Windows may show "Windows protected your PC" because the program is not code-signed; choose **More info**, then **Run anyway**. Some antivirus tools flag any program that watches the keyboard.
3. Read the description of what is recorded, tick the agreement box and press **Install**. No administrator rights are needed; it installs for the current user in `%LOCALAPPDATA%\Programs\AgenticRecorder`.

It then starts recording, opens the dashboard, adds a desktop shortcut and (unless you untick it) starts at every sign-in. To remove it, use Windows Settings > Apps > Installed apps > Agentic Recorder > Uninstall. Recordings in `Documents\AgenticData` are kept until you delete them.

`AgenticRecorder-<version>-portable.zip` is the same app as a folder with no installer. For unattended installs: `AgenticRecorderSetup.exe --silent --accept [--dir DIR] [--no-autostart] [--no-shortcut] [--no-start]`; it refuses to run silently without `--accept`.

The packaged app leaves out two optional commands that need extra packages: `analyze` (DuckDB) and `describe --send` (Anthropic SDK). Run from source for those.

To build a release yourself: `python -m pip install pyinstaller`, then `python packaging/build.py`. The results appear in `packaging/dist/`.

## Status

| Milestone | State |
|---|---|
| 0. Evaluate existing recorders | Done by reading their code; decision was to build. Neither was installed or run |
| 1. Windows core | Done. The "full day of use" check has not been run |
| 2. Dashboard and replay viewer | Done |
| 3. Elements, privacy filter, clipboard, markers, browser site | Done. Browser site capture was probed against one open browser window, not tested in a recorded session |
| 4. Continuous video | Done. Alignment was measured over seconds, not over an hour |
| 5. macOS | Not started. `agentic_recorder/platform_macos.py` is a placeholder listing what to implement |
| 6. Labelling | Rule-based labels, an intent prompt, benchmark export and Parquet export done. Model-written descriptions are written and tested against a stand-in client only; no live API call has been made |
| 7. Upload and cloud pipeline | Uploader and a reference ingestion server done and tested on one machine. No cloud deployment, stream or database |

**Design notes and gaps**

- Written in Python, not Rust and Tauri.
- The dashboard opens in the default browser, not an embedded web view.
- There is no `index.sqlite`; the viewer reads the session files directly.
- Interface elements are separate `element` events that point at their click with `data.ref`.
- `drag`, `dialog`, `notification`, `file`, `ime` and `tree_snapshot` events from the spec are not emitted.
- Pointer movement records positions sampled at 30 per second, not raw device deltas.
- Touchpad gestures (two-finger scroll, pinch, multi-finger swipe) are read from the touchpad itself as `touchpad_gesture` events. Touch-screen input is not captured.
- Video is 10 frames per second by default (training pipelines for this kind of data commonly use 20 to 30). Raise `video.fps` if the machine can afford it.
- The uploader sends whole sessions after they close, not a live event stream, and does not yet pass deletions on to the server.

## Install

```
python -m venv .venv
.venv\Scripts\python -m pip install -e .[video,analysis]
```

Requires Python 3.10 or later on Windows 10 or 11. Without the `video` extra the recorder falls back to periodic screenshots.

## Use

```
agentic-recorder start            start recording in the background
agentic-recorder status           is it healthy?
agentic-recorder dashboard        open the dashboard and replay viewer
agentic-recorder pause | resume
agentic-recorder mark task_start  also: task_end, mistake, note "text"
agentic-recorder delete-last 10   delete the last 10 minutes of this session
agentic-recorder stop

agentic-recorder open             start it if needed and open the dashboard (what the desktop shortcut runs)
agentic-recorder autostart enable start at every login (disable to undo)
agentic-recorder shortcut         put a shortcut on the desktop
agentic-recorder uninstall        stop it and remove start at login and the shortcut
agentic-recorder verify latest    check a session; also: all, or a session ID
agentic-recorder selftest         inject known input and measure capture
agentic-recorder selftest --full  also click and type in a test window, and measure video alignment
agentic-recorder ask              show the "what are you working on?" prompt now
agentic-recorder label latest     write rule-based labels to labels/
agentic-recorder describe latest  show what would be sent to the Claude API to write goals and steps
agentic-recorder describe latest --send    send it and write the descriptions to labels/
agentic-recorder benchmark        build grounding, action, recovery and task sets in exports/
agentic-recorder analyze --export DuckDB summaries and Parquet export
agentic-recorder viewer           open the viewer when the recorder is not running
agentic-recorder upload           send finished sessions now (only if upload is configured)
agentic-recorder ingest-server --dir D --token T    run the reference ingestion server
```

If `agentic-recorder` is not on the path, use `.venv\Scripts\python -m agentic_recorder ...`.

A tray icon shows the state at all times: a red dot while recording, pause bars while not. Its menu has pause, the dashboard, the data folder, delete the last 10 minutes, and quit.

Hotkeys, all with Ctrl+Alt+Shift: **P** pause or resume, **S** task start, **E** task end, **X** mistake.

## Where the data goes

`Documents\AgenticData\` (set `AGENTIC_DATA_DIR` to use another folder).

```
AgenticData/
  config.json       settings and the block list; edit, then restart the recorder
  device.json       device and user identifiers, device type, displays
  sessions/2026-11-30/s_20261130_140220/
      session.json        start, end, counts
      events-000.jsonl    one event per line
      mouse-000.jsonl     pointer movement samples
      frames/*.jpg        a screenshot at each click; the name starts with the time in microseconds
      video/seg-0000.mp4  five-minute video segments
      video/seg-0000.json the capture time of every frame in the segment
  labels/<session>.jsonl  labels; raw data is never edited
  health/           heartbeat.json, self-test reports
  exports/          Parquet files from `analyze --export`
  logs/recorder.log
```

Every event has `ts_utc`, `ts_mono_us`, `device_type`, `app`, `window`, `display`, `type`, `source` (`human` or `injected`) and `privacy`. A session ends on stop, screen lock, sleep or five minutes without input; the next input starts a new one.

**Video.** A frame is written only when the screen changes. A frame at `pts` microseconds in a segment was captured at the segment's `start_mono_us + pts`, on the same clock as the events; the segment's `.json` lists every frame's time. The picture is the whole monitor at up to 1920 pixels wide.

The folder is not encrypted. It is a detailed record of what was on screen, so treat it as sensitive.

## What is not recorded

These are defaults in `config.json`.

- **Typed characters.** A key event for a letter, digit or symbol says only that a character key was pressed. Shortcuts and keys such as Enter, Backspace and arrows are recorded by name. Set `capture.text` to `true` to record characters.
- **Password fields.** No key events at all while one has focus.
- **Blocked applications and windows.** Password managers, mail, chat and video-call apps by executable name; private browsing, mail, banking and sign-in pages by window title. While one is in front, no input, element, screenshot or video frame is recorded and the window title is withheld. A click that lands on a blocked window is recorded without a screenshot.
- **Web addresses.** For browsers only the host name is recorded (`url_change` events), for example `docs.python.org`. Set `capture.full_url` to record the whole address, or `capture.browser_domain` to `false` to record none.
- **Blocked sites.** In a browser the host name in the address bar is checked against `privacy.blocked_sites` (mail, chat and sign-in sites by default). This catches pages whose titles look innocent. A browser's title is held back until its site is known.
- **Everything not chosen, if you prefer.** Set `privacy.mode` to `"allowlist"` and list `allowed_apps` (and optionally `allowed_sites`) to record only those; a browser page is then blocked until its site is known to be listed.
- **Other windows.** Screenshots cover only the window in use, and in video everything outside it is black. Set `capture.frame_scope` to `active_monitor` or `all` for more context; blocked windows are then painted black.
- **The moment before a block.** A page can appear slightly before its window title changes. Video frames are held for half a second before being written and are discarded if a block or pause starts in that time; screenshots from the last 0.6 seconds are deleted.

Site rules rely on reading the address bar, which takes a few tens of milliseconds; the half-second hold-back covers that gap for video, but an element lookup can slip through in it. Title matching remains a blunt tool: outside browsers, a sensitive window whose title matches no pattern will be recorded. Review the block list before recording anything that matters, and get consent before recording anyone else.

## Away mode

After a minute without input, or when the screen is locked, nothing is captured and the recorder slows itself down: housekeeping checks run every 2 seconds, not every half second; the heartbeat is written once a minute, not every 5 seconds; the screenshot and video loops sleep; and the input process wakes 4 times a second, not 80. The first key press, mouse movement or touchpad touch brings everything back to full speed at once, and that input is recorded normally. After five idle minutes the session is closed, so no events at all are written until you return. Settings are `session.away_mode`, `away_tick_s` and `away_heartbeat_s`.

## Typed text, where you choose

Typed characters stay off everywhere unless you list places for them:

```
"capture": {"text_apps": ["notepad.exe"], "text_sites": ["claude.ai", "chatgpt.com"]}
```

In those places typing is collected per field and written as one `text_input` event when you press Enter or Tab, click, change window or pause. Before it is written it is redacted on this machine: emails, numbers of seven or more digits, known key formats and anything labelled as a password become `[email]`, `[number]`, `[secret]`. The individual key events stay masked. Password fields are never collected. Redaction is a safety net, not a guarantee; free text can hold private things no pattern recognises.

## Intent prompt

About every 30 minutes, shortly after you switch application, a small window in the corner asks "What are you working on right now?". It does not take the keyboard, and closes itself after 25 seconds if ignored. The answer is saved as an `intent_prompt` event and becomes an `intent` label on the work around it. Turn it off with `"intent_prompt": {"enabled": false}`.

## Checking that it works

1. **Dashboard.** Recording state, time since the last event, input hook status, video frames, events per minute and a session list.
2. **`verify`.** Reports lost events (gaps in `seq`), timestamps out of order, clock disagreement, unreleased keys, clicks without a screenshot within 200 ms, clicks without an element, missing screenshot files, video segments whose frame count or timestamps are wrong, heartbeat gaps and sensor restarts.
3. **`selftest`.** Injects key presses and reports how many were captured and the timing error. With `--full` it also clicks in its own test window and reports position error and how long after each click the video shows its effect.
4. **`analyze`.** DuckDB queries over the JSON Lines files; the SQL is in `agentic_recorder/analysis.py` and works in any DuckDB shell.
5. **Replay.** Open a session from the dashboard. The video (or screenshots) plays back with the pointer trail, click rings, the clicked element's box and the keys pressed. Clicks that look wrong are flagged and "Next flagged" jumps to them. Add `&t=12.5` to the address to open at 12.5 seconds.
6. **Tests.** `python -m pytest tests` covers the event pipeline, privacy rules, labels and upload with simulated input.

## Labels

`agentic-recorder label` writes one JSON line per label, each with the rule that made it, a confidence and the span it covers (`start_seq` to `end_seq`).

| Type | Meaning |
|---|---|
| `task`, `mistake`, `note` | The user's own markers |
| `activity_segment` | A stretch of use between idle, pause or blocked spans, with its chain of applications |
| `correction` | Undo, a run of backspaces, Escape, or navigating back |
| `copy_paste` | A copy followed by a paste, and whether it crossed applications |
| `barrier` | A sign-in page or password field came up |
| `synthetic_input` | A run of input produced by software, not a person |
| `intent` | What the user said they were doing, from the intent prompt |
| `task_description` | A goal, steps and outcome written by a model (`describe --send`), layer 3 |

`describe` builds a text digest of each stretch of activity (applications, sites, clicked controls, shortcuts, any captured text or stated intent; never screenshots) and shows it. Only with `--send` is it sent to the Claude API, which returns a goal, steps, an outcome and a confidence. It needs `pip install anthropic` and credentials. If a safety check declines a request the API retries it on a fallback model in the same call.

## Benchmark export

`agentic-recorder benchmark` turns closed sessions into four sets under `exports/benchmark-<time>/`: `grounding/` (screenshot, click point and clicked element per click), `actions/` (every action placed on its video frame), `recovery/` (each correction with the events around it) and `tasks/` (candidate task spans with any stated intent or model description). `summary.json` has the counts.

## Upload

Off by default. To turn it on, set in `config.json`:

```
"upload": {"enabled": true, "url": "https://your-server", "token": "shared-secret", "interval_s": 60}
```

Finished sessions are then sent file by file with a SHA-256 each; the server ignores repeats, so an interrupted upload simply runs again. When the data folder is nearly full, the oldest sessions the server has confirmed are deleted locally (`storage.prune_uploaded`); sessions that were never uploaded are never deleted. `agentic-recorder ingest-server` is a reference server that stores what it receives on local disk and reports per-device totals at `/v1/status`. It speaks plain HTTP, so put it behind TLS before using it across a network.

## Known limits

- Input sent to windows running as administrator is not visible to the recorder.
- Asking applications for interface elements can switch on their accessibility support, which may slow some of them, browsers in particular.
- CPU use on the laptop it was built on, with a 4K display: about 20% of one core in light use and about 40% while the screen changes continuously. Video runs at up to 10 frames per second during input and 2 otherwise. Getting to 20 to 30 frames per second at a few percent CPU needs native capture with GPU scaling and encoding, which has not been built.
- Touch-screen input is not captured, and the touchpad reader has only been exercised on one precision touchpad.
- Changing the display layout (plugging in a monitor) while recording may stop video until the recorder is restarted.
- Deleting "the last N minutes" removes whole video segments that overlap the span, so up to five extra minutes of video can go.
- When the data folder passes `storage.max_gb` (8 GB) or the disk has under `storage.min_free_gb` (2 GB) free, screenshots and video stop and the dashboard warns. Nothing is deleted automatically.
- The tray icon was started without errors but not checked by eye.
