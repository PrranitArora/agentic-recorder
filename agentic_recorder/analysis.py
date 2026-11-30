"""Summaries of the recorded data with DuckDB, straight from the JSON Lines files.

The queries here are also examples: the same SQL works in the DuckDB shell or
from pandas, because the files are plain newline-delimited JSON.
"""

from __future__ import annotations

from pathlib import Path

EVENT_COLUMNS = {
    "seq": "BIGINT", "event_id": "VARCHAR", "ts_utc": "TIMESTAMP", "ts_mono_us": "BIGINT",
    "session_id": "VARCHAR", "device_id": "VARCHAR", "user_id": "VARCHAR", "device_type": "VARCHAR",
    "os": "VARCHAR", "os_version": "VARCHAR",
    "app": "STRUCT(name VARCHAR, exe VARCHAR, pid BIGINT)",
    "window": "STRUCT(id BIGINT, title VARCHAR, class VARCHAR)",
    "display": "STRUCT(id VARCHAR, width BIGINT, height BIGINT, scale DOUBLE)",
    "type": "VARCHAR", "source": "VARCHAR",
    "privacy": "STRUCT(redacted BOOLEAN, reason VARCHAR)",
    "data": "JSON",
}
MOUSE_COLUMNS = {
    "seq": "BIGINT", "ts_utc": "TIMESTAMP", "ts_mono_us": "BIGINT", "type": "VARCHAR",
    "device_type": "VARCHAR", "app": "VARCHAR", "x": "BIGINT", "y": "BIGINT", "source": "VARCHAR",
}

QUERIES = [
    ("Sessions", """
        SELECT session_id, min(ts_utc) AS started, round(date_diff('second', min(ts_utc), max(ts_utc)) / 60.0, 1) AS minutes,
               count(*) AS events, count(*) FILTER (WHERE type = 'frame') AS screenshots
        FROM events GROUP BY session_id ORDER BY started DESC LIMIT 20"""),
    ("Events by type", """
        SELECT type, count(*) AS events, count(*) FILTER (WHERE source = 'injected') AS injected,
               count(*) FILTER (WHERE privacy.redacted) AS redacted
        FROM events GROUP BY type ORDER BY events DESC"""),
    ("Events per hour (UTC)", """
        SELECT date_trunc('hour', ts_utc) AS hour,
               count(*) FILTER (WHERE type = 'key_down') AS key_presses,
               count(*) FILTER (WHERE type = 'mouse_down') AS clicks,
               count(*) FILTER (WHERE type = 'scroll') AS scrolls,
               count(*) FILTER (WHERE type = 'frame') AS screenshots
        FROM events GROUP BY hour ORDER BY hour DESC LIMIT 24"""),
    ("Active minutes by application (5-second slots with input)", """
        WITH input AS (
            SELECT app.exe AS app, ts_utc FROM events WHERE type IN ('key_down', 'mouse_down', 'scroll') AND app.exe IS NOT NULL
            UNION ALL SELECT app, ts_utc FROM mouse WHERE app IS NOT NULL
        ), slots AS (
            SELECT epoch(ts_utc)::BIGINT // 5 AS slot, arg_max(app, ts_utc) AS app FROM input GROUP BY slot
        )
        SELECT app, round(count(*) * 5 / 60.0, 1) AS active_minutes FROM slots GROUP BY app ORDER BY active_minutes DESC LIMIT 15"""),
    ("Shortcuts", """
        SELECT data->>'name' AS shortcut, data->>'combo' AS combo, count(*) AS uses
        FROM events WHERE type = 'shortcut' GROUP BY ALL ORDER BY uses DESC LIMIT 15"""),
    ("Corrections (signals for error-recovery labelling)", """
        SELECT 'undo' AS signal, count(*) AS n FROM events WHERE type = 'shortcut' AND data->>'name' = 'undo'
        UNION ALL SELECT 'redo', count(*) FROM events WHERE type = 'shortcut' AND data->>'name' = 'redo'
        UNION ALL SELECT 'backspace', count(*) FROM events WHERE type = 'key_down' AND data->>'key' = 'backspace'
        UNION ALL SELECT 'delete', count(*) FROM events WHERE type = 'key_down' AND data->>'key' = 'delete'
        UNION ALL SELECT 'escape', count(*) FROM events WHERE type = 'key_down' AND data->>'key' = 'escape'
        UNION ALL SELECT 'back', count(*) FROM events WHERE type = 'shortcut' AND data->>'name' = 'back'"""),
    ("Clicked element roles", """
        SELECT data->'element'->>'role' AS role, count(*) AS clicks
        FROM events WHERE type = 'element' AND data->>'query' = 'point' AND data->>'status' = 'ok'
        GROUP BY role ORDER BY clicks DESC LIMIT 15"""),
    ("Click coverage", """
        WITH clicks AS (SELECT event_id FROM events WHERE type = 'mouse_down'),
             framed AS (SELECT DISTINCT data->>'ref' AS ref FROM events WHERE type = 'frame' AND data->>'trigger' = 'click'),
             found AS (SELECT DISTINCT data->>'ref' AS ref FROM events WHERE type = 'element' AND data->>'status' = 'ok')
        SELECT count(*) AS clicks,
               count(framed.ref) AS with_screenshot, count(found.ref) AS with_element
        FROM clicks LEFT JOIN framed ON framed.ref = clicks.event_id LEFT JOIN found ON found.ref = clicks.event_id"""),
]


def _columns(spec: dict) -> str:
    return "{" + ", ".join(f"'{name}': '{kind}'" for name, kind in spec.items()) + "}"


def connect(root: Path, day: str | None = None):
    """A DuckDB connection with `events` and `mouse` views over the recorded files."""
    import duckdb

    pattern = f"{day}/*" if day else "*/*"
    base = (root / "sessions").as_posix()
    event_files = sorted((root / "sessions").glob(f"{pattern}/events-*.jsonl"))
    mouse_files = sorted((root / "sessions").glob(f"{pattern}/mouse-*.jsonl"))
    con = duckdb.connect()
    if not event_files:
        return None
    con.execute(f"""CREATE VIEW events AS SELECT * FROM read_json('{base}/{pattern}/events-*.jsonl',
                    format = 'newline_delimited', columns = {_columns(EVENT_COLUMNS)})""")
    if any(path.stat().st_size for path in mouse_files):
        con.execute(f"""CREATE VIEW mouse AS SELECT * FROM read_json('{base}/{pattern}/mouse-*.jsonl',
                        format = 'newline_delimited', columns = {_columns(MOUSE_COLUMNS)})""")
    else:
        con.execute("CREATE VIEW mouse AS SELECT NULL::BIGINT AS seq, NULL::TIMESTAMP AS ts_utc, NULL::BIGINT AS ts_mono_us, "
                    "NULL::VARCHAR AS type, NULL::VARCHAR AS device_type, NULL::VARCHAR AS app, NULL::BIGINT AS x, "
                    "NULL::BIGINT AS y, NULL::VARCHAR AS source WHERE false")
    return con


def _print_table(title: str, columns: list[str], rows: list[tuple]) -> None:
    print(f"\n{title}")
    if not rows:
        print("  (none)")
        return
    cells = [[("" if v is None else str(v)) for v in row] for row in rows]
    widths = [max(len(columns[i]), *(len(r[i]) for r in cells)) for i in range(len(columns))]
    print("  " + "  ".join(c.ljust(w) for c, w in zip(columns, widths)))
    print("  " + "  ".join("-" * w for w in widths))
    for row in cells:
        print("  " + "  ".join(v.ljust(w) for v, w in zip(row, widths)).encode("ascii", "replace").decode())


def run_analysis(root: Path, day: str | None = None, export: bool = False) -> int:
    try:
        con = connect(root, day)
    except ImportError:
        print("DuckDB is not installed. Install it with: pip install duckdb")
        return 1
    if con is None:
        print("No recorded sessions found" + (f" for {day}." if day else "."))
        return 1
    for title, sql in QUERIES:
        result = con.execute(sql)
        _print_table(title, [d[0] for d in result.description], result.fetchall())
    if export:
        out = root / "exports"
        out.mkdir(exist_ok=True)
        suffix = day or "all"
        events_path = (out / f"events-{suffix}.parquet").as_posix()
        mouse_path = (out / f"mouse-{suffix}.parquet").as_posix()
        con.execute(f"COPY (SELECT * REPLACE (data::VARCHAR AS data) FROM events ORDER BY ts_utc) TO '{events_path}' (FORMAT parquet)")
        con.execute(f"COPY (SELECT * FROM mouse ORDER BY ts_utc) TO '{mouse_path}' (FORMAT parquet)")
        print(f"\nExported {events_path} and {mouse_path}")
    return 0
