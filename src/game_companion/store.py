"""The state store the program owns: SQLite, one file, safe across restarts.

Tables:
- readings: every frame read, with its fields, tokens and cost
- events: the timeline (tracker changes, places, completions, goal picks)
- kv: current state as JSON values (progress, goal, tracker, place, plan)
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

SCHEMA = """
CREATE TABLE IF NOT EXISTS readings (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    session INTEGER NOT NULL,
    source TEXT,
    frame TEXT,
    screen TEXT,
    data TEXT,
    model TEXT,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cache_read INTEGER,
    cache_write INTEGER,
    cost REAL,
    ms INTEGER,
    error TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    session INTEGER NOT NULL,
    kind TEXT NOT NULL,
    data TEXT
);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS calls (
    id INTEGER PRIMARY KEY,
    ts REAL NOT NULL,
    session INTEGER NOT NULL,
    kind TEXT NOT NULL,
    model TEXT,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cache_read INTEGER,
    cache_write INTEGER,
    cost REAL,
    ms INTEGER
);
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY,
    started REAL NOT NULL,
    ended REAL
);
CREATE INDEX IF NOT EXISTS readings_session ON readings(session, ts);
CREATE INDEX IF NOT EXISTS events_session ON events(session, ts);
"""

DEFAULT_PROGRESS = {
    # Completions John stated or confirmed, and those the rules confirmed from two signals.
    "confirmed": [],
    # confirmed plus what they imply (see progress.infer_completed).
    "completed": [],
    # Completions seen on screen but not yet confirmed by a second signal or by John.
    "pending": [],
    "level": None,
    "hero": "naoe",
    "region": None,
}


class Store:
    def __init__(self, path: Path | str):
        self.path = str(path)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=10)
        self._db.row_factory = sqlite3.Row
        self._depth = 0
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)
        self.session = self._open_session()

    @contextmanager
    def tx(self):
        """One write transaction; nested calls join the outer one.

        BEGIN IMMEDIATE takes SQLite's write lock up front, so a read-modify-write
        here cannot interleave with another process (the CLI confirming a mission).
        """
        with self._lock:
            outer = self._depth == 0
            if outer:
                self._db.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield self
            except BaseException:
                self._depth -= 1
                if outer:
                    self._db.execute("ROLLBACK")
                raise
            self._depth -= 1
            if outer:
                self._db.execute("COMMIT")

    def _write(self, sql: str, args: tuple) -> sqlite3.Cursor:
        with self.tx():
            return self._db.execute(sql, args)

    # Sessions --------------------------------------------------------------

    def _open_session(self) -> int:
        return int(self._write("INSERT INTO sessions(started) VALUES (?)", (time.time(),)).lastrowid)

    def close_session(self) -> None:
        self._write("UPDATE sessions SET ended=? WHERE id=?", (time.time(), self.session))

    def session_started(self) -> float:
        with self._lock:
            row = self._db.execute("SELECT started FROM sessions WHERE id=?", (self.session,)).fetchone()
            return float(row["started"])

    # Key-value state -------------------------------------------------------

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def put(self, key: str, value: Any) -> None:
        self._write(
            "INSERT INTO kv(key, value, ts) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, ts=excluded.ts",
            (key, json.dumps(value, sort_keys=True), time.time()),
        )

    def progress(self) -> dict:
        p = dict(DEFAULT_PROGRESS)
        p.update(self.get("progress", {}))
        return p

    def put_progress(self, p: dict) -> None:
        p = dict(p)
        p["confirmed"] = sorted(set(p.get("confirmed", [])))
        p["completed"] = sorted(set(p.get("completed", [])) | set(p["confirmed"]))
        p["pending"] = [x for x in p.get("pending", []) if x not in set(p["completed"])]
        self.put("progress", p)

    def update_progress(self, fn: Callable[[dict], dict | None]) -> dict:
        """Read, change and write progress in one transaction."""
        with self.tx():
            p = self.progress()
            out = fn(p)
            p = out if out is not None else p
            self.put_progress(p)
            return self.progress()

    # Readings and events ---------------------------------------------------

    def add_reading(self, *, source: str, frame: str | None, result, ts: float | None = None) -> int:
        r = result.reading
        u = result.usage or {}
        with self.tx():
            cur = self._db.execute(
                "INSERT INTO readings(ts, session, source, frame, screen, data, model, input_tokens, output_tokens,"
                " cache_read, cache_write, cost, ms, error) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    ts or time.time(),
                    self.session,
                    source,
                    frame,
                    r.screen if r else None,
                    r.model_dump_json() if r else None,
                    result.model,
                    u.get("input_tokens"),
                    u.get("output_tokens"),
                    u.get("cache_read_input_tokens"),
                    u.get("cache_creation_input_tokens"),
                    result.cost_usd,
                    result.ms,
                    result.error,
                ),
            )
            return int(cur.lastrowid)

    def add_event(self, kind: str, data: dict | None = None, ts: float | None = None) -> None:
        self._write(
            "INSERT INTO events(ts, session, kind, data) VALUES (?,?,?,?)",
            (ts or time.time(), self.session, kind, json.dumps(data or {}, sort_keys=True)),
        )

    def events(self, session: int | None = None, kinds: tuple[str, ...] | None = None) -> list[dict]:
        sql = "SELECT ts, kind, data FROM events WHERE session=?"
        args: list[Any] = [session or self.session]
        if kinds:
            sql += " AND kind IN (%s)" % ",".join("?" * len(kinds))
            args.extend(kinds)
        sql += " ORDER BY ts, id"
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [{"ts": r["ts"], "kind": r["kind"], **json.loads(r["data"] or "{}")} for r in rows]

    def recent_readings(self, n: int = 20, session: int | None = None) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT ts, source, frame, screen, data, cost, ms, error FROM readings WHERE session=? "
                "ORDER BY ts DESC, id DESC LIMIT ?",
                (session or self.session, n),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["data"] = json.loads(d["data"]) if d["data"] else None
            out.append(d)
        return out

    def add_call(self, kind: str, model: str, usage: dict, cost: float, ms: int) -> None:
        """A model call other than a frame read (a question, an event)."""
        self._write(
            "INSERT INTO calls(ts, session, kind, model, input_tokens, output_tokens, cache_read, cache_write, cost, ms)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (time.time(), self.session, kind, model, usage.get("input_tokens"), usage.get("output_tokens"),
             usage.get("cache_read_input_tokens"), usage.get("cache_creation_input_tokens"), cost, ms),
        )

    def session_cost(self, session: int | None = None) -> float:
        sid = session or self.session
        with self._lock:
            a = self._db.execute("SELECT COALESCE(SUM(cost), 0) AS c FROM readings WHERE session=?", (sid,)).fetchone()
            b = self._db.execute("SELECT COALESCE(SUM(cost), 0) AS c FROM calls WHERE session=?", (sid,)).fetchone()
        return float(a["c"]) + float(b["c"])
