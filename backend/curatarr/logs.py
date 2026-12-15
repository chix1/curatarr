"""The log: what Curatarr does, which program it asks, within which job, and how long it takes.

Kept in its own database (/config/logs.db) so a large log never slows the library down, and
thinned out by age (Settings → Logs → keep for N days). Everything is captured without the rest
of the code having to remember it:

- every request to another program (Plex, Radarr, Sonarr, Bazarr, Muxarr, Lingarr…) with its
  status and time
- every external tool Curatarr runs (ffprobe, ffmpeg, ffsubsync, mkvpropedit, alass, subcleaner…)
  with its exit code and time, and its last output lines when it fails
- each step of a job (the job's progress messages) with how long the step took, and the job's
  start, end and total time
- everything in Activity, and Python's own warnings and errors with their stack trace

Each line carries the job it belongs to (a context variable set when a job starts), so one job's
lines can be read together. Saved API keys and tokens are masked before anything is written.
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import os
import queue
import sqlite3
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .db import CONFIG_DIR, DB_PATH

LOG_DB = CONFIG_DIR / "logs.db"
LEVELS = {"debug": 10, "info": 20, "success": 20, "warning": 30, "error": 40}

# (job id, job title) of the job the current task runs in
current_job: contextvars.ContextVar[tuple[int, str] | None] = contextvars.ContextVar("current_job", default=None)

SCHEMA = """
CREATE TABLE IF NOT EXISTS log (
    id          INTEGER PRIMARY KEY,
    ts          TEXT NOT NULL,
    level       TEXT NOT NULL,
    source      TEXT NOT NULL,
    job_id      INTEGER,
    job_title   TEXT,
    item_id     INTEGER,
    message     TEXT NOT NULL,
    duration_ms INTEGER,
    detail      TEXT
);
CREATE INDEX IF NOT EXISTS log_ts ON log(ts);
CREATE INDEX IF NOT EXISTS log_job ON log(job_id);
CREATE INDEX IF NOT EXISTS log_level ON log(level);
CREATE INDEX IF NOT EXISTS log_source ON log(source);
"""

_q: queue.Queue = queue.Queue(maxsize=50000)
_thread: threading.Thread | None = None
_secrets: list[str] = []
_secrets_at = 0.0
_listeners: list = []          # callables(row) for live updates, called on the event loop
_loop: asyncio.AbstractEventLoop | None = None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _redact(text):
    if not text:
        return text
    for s in _secrets:
        text = text.replace(s, "•••")
    return text


def _refresh_secrets():
    """Saved API keys and tokens, read from the main database now and then (in the writer thread)."""
    global _secrets, _secrets_at
    if time.monotonic() - _secrets_at < 300:
        return
    _secrets_at = time.monotonic()
    try:
        con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=5)
        try:
            rows = con.execute("SELECT api_key FROM connection WHERE length(api_key) >= 4").fetchall()
        finally:
            con.close()
        _secrets = sorted({r[0] for r in rows if r[0]}, key=len, reverse=True)
    except sqlite3.Error:
        pass


def _retention_days() -> int:
    try:
        con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=5)
        try:
            row = con.execute("SELECT value FROM setting WHERE key='log_retention_days'").fetchone()
        finally:
            con.close()
        return max(1, int(json.loads(row[0]))) if row else 14
    except (sqlite3.Error, ValueError, TypeError):
        return 14


def _writer():
    con = sqlite3.connect(str(LOG_DB), timeout=30, check_same_thread=False)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    last_trim = 0.0
    while True:
        batch = [_q.get()]
        try:
            while len(batch) < 500:
                batch.append(_q.get_nowait())
        except queue.Empty:
            pass
        _refresh_secrets()
        rows = [(r["ts"], r["level"], r["source"], r["job_id"], r["job_title"], r["item_id"], _redact(r["message"]),
                 r["duration_ms"], _redact(r["detail"])) for r in batch if r is not None]
        try:
            con.executemany("INSERT INTO log (ts, level, source, job_id, job_title, item_id, message, duration_ms, detail) "
                            "VALUES (?,?,?,?,?,?,?,?,?)", rows)
            con.commit()
        except sqlite3.Error:
            pass
        if time.monotonic() - last_trim > 3600:
            last_trim = time.monotonic()
            cutoff = (datetime.now(timezone.utc) - timedelta(days=_retention_days())).isoformat()
            try:
                con.execute("DELETE FROM log WHERE ts < ?", (cutoff,))
                con.commit()
            except sqlite3.Error:
                pass


def write(level: str, source: str, message: str, *, duration_ms: int | None = None, detail=None,
          item_id: int | None = None, job: tuple[int, str] | None = None) -> None:
    """Add a line. Never blocks and never raises: logging must not break the work it describes."""
    try:
        j = job or current_job.get()
        row = {"ts": _now(), "level": level if level in LEVELS else "info", "source": source or "curatarr",
               "job_id": j[0] if j else None, "job_title": j[1] if j else None, "item_id": item_id,
               "message": str(message)[:4000], "duration_ms": duration_ms,
               "detail": json.dumps(detail, default=str)[:20000] if detail is not None else None}
        _q.put_nowait(row)
        if _listeners and _loop:
            for fn in list(_listeners):
                _loop.call_soon_threadsafe(fn, {**row, "message": _redact(row["message"])})
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------- capturing

class _Handler(logging.Handler):
    """Python's own logging (warnings, errors and stack traces from anywhere) into the log."""
    def emit(self, record: logging.LogRecord):
        if record.name.startswith(("uvicorn.access", "httpx", "httpcore", "aiosqlite", "asyncio")) and record.levelno < 30:
            return
        name = record.name.split(".")[-1] if record.name.startswith("curatarr") else record.name.split(".")[0]
        level = "error" if record.levelno >= 40 else "warning" if record.levelno >= 30 else "info" if record.levelno >= 20 else "debug"
        detail = None
        if record.exc_info:
            detail = {"traceback": "".join(traceback.format_exception(*record.exc_info))[-8000:]}
        write(level, name, record.getMessage(), detail=detail)


_real_exec = asyncio.create_subprocess_exec


async def _exec_logged(program, *args, **kw):
    """Every external tool run: what, how long, and the exit code."""
    name = Path(str(program)).name
    if name.startswith("python"):
        name = Path(str(args[0])).stem if args else name      # e.g. subcleaner.py
    started = time.monotonic()
    shown = " ".join(str(a) for a in args[:12])
    write("debug", name, f"run: {name} {shown}"[:600])
    proc = await _real_exec(program, *args, **kw)
    job = current_job.get()

    async def watch():
        code = await proc.wait()
        ms = int((time.monotonic() - started) * 1000)
        write("info" if code in (0, 1) else "warning", name, f"{name} finished in {_dur(ms)} (exit {code})",
              duration_ms=ms, job=job, detail={"args": [str(a) for a in args][:40]})
    asyncio.get_running_loop().create_task(watch())
    return proc


def _dur(ms: int) -> str:
    if ms < 1000:
        return f"{ms} ms"
    s = ms / 1000
    if s < 120:
        return f"{s:.1f} s"
    return f"{int(s // 60)} min {int(s % 60)} s"


def install():
    """Start the writer and hook into Python logging and subprocesses. Called once at startup."""
    global _thread, _loop
    if _thread:
        return
    LOG_DB.parent.mkdir(parents=True, exist_ok=True)
    _thread = threading.Thread(target=_writer, name="curatarr-log", daemon=True)
    _thread.start()
    _loop = asyncio.get_event_loop()
    h = _Handler(level=logging.INFO)
    logging.getLogger().addHandler(h)
    asyncio.create_subprocess_exec = _exec_logged
    write("info", "curatarr", f"Log started (kept {_retention_days()} days, {LOG_DB})")


def listen(fn):
    _listeners.append(fn)


def unlisten(fn):
    if fn in _listeners:
        _listeners.remove(fn)


# ---------------------------------------------------------------- reading

def _query(sql: str, args: tuple) -> list[dict]:
    con = sqlite3.connect(f"file:{LOG_DB}?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(sql, args).fetchall()]
    finally:
        con.close()


def _where(level=None, source=None, job_id=None, q=None, before_id=None, since=None, after_id=None):
    w, a = [], []
    if level == "warnings":
        w.append("level IN ('warning','error')")
    elif level == "errors":
        w.append("level='error'")
    elif level != "debug":
        w.append("level != 'debug'")
    if source:
        w.append("source IN (%s)" % ",".join("?" * len(source.split(","))))
        a += source.split(",")
    if job_id:
        w.append("job_id=?")
        a.append(job_id)
    if q:
        w.append("(message LIKE ? OR detail LIKE ? OR job_title LIKE ?)")
        a += [f"%{q}%"] * 3
    if before_id:
        w.append("id < ?")
        a.append(before_id)
    if since:
        w.append("ts >= ?")
        a.append(since)
    if after_id:
        w.append("id > ?")
        a.append(after_id)
    return (" WHERE " + " AND ".join(w)) if w else "", tuple(a)


async def read(level=None, source=None, job_id=None, q=None, before_id=None, after_id=None, limit=300) -> dict:
    if not LOG_DB.exists():
        return {"lines": [], "sources": [], "jobs": []}
    where, args = _where(level, source, job_id, q, before_id, after_id=after_id)
    lines = await asyncio.to_thread(_query, f"SELECT * FROM log{where} ORDER BY id DESC LIMIT ?", args + (min(limit, 2000),))
    for ln in lines:
        if ln.get("detail"):
            try:
                ln["detail"] = json.loads(ln["detail"])
            except ValueError:
                pass
    return {"lines": lines}


async def facets() -> dict:
    """Programs and recent jobs that have lines, for the filters."""
    if not LOG_DB.exists():
        return {"sources": [], "jobs": [], "size": 0, "oldest": None}
    since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    sources = await asyncio.to_thread(_query, "SELECT source, count(*) AS n, sum(level='error') AS errors, "
                                      "sum(level='warning') AS warnings FROM log GROUP BY source ORDER BY n DESC", ())
    jobs = await asyncio.to_thread(_query, "SELECT job_id, job_title, min(ts) AS started, max(ts) AS last, count(*) AS n, "
                                   "sum(level='error') AS errors, sum(level='warning') AS warnings FROM log "
                                   "WHERE job_id IS NOT NULL AND ts >= ? GROUP BY job_id ORDER BY job_id DESC LIMIT 200", (since,))
    oldest = await asyncio.to_thread(_query, "SELECT min(ts) AS ts FROM log", ())
    size = sum(p.stat().st_size for p in LOG_DB.parent.glob(LOG_DB.name + "*") if p.exists())
    return {"sources": sources, "jobs": jobs, "size": size, "oldest": oldest[0]["ts"] if oldest else None}


async def job_summary(job_id: int) -> dict:
    """Where a job's time went: its slowest steps, tools and requests."""
    rows = await asyncio.to_thread(_query, "SELECT source, message, duration_ms, ts FROM log WHERE job_id=? AND duration_ms IS NOT NULL "
                                   "ORDER BY duration_ms DESC LIMIT 15", (job_id,))
    by_source = await asyncio.to_thread(_query, "SELECT source, count(*) AS n, sum(duration_ms) AS ms FROM log "
                                        "WHERE job_id=? AND duration_ms IS NOT NULL AND message NOT LIKE 'Step:%' "
                                        "AND message NOT LIKE 'Job %' GROUP BY source ORDER BY ms DESC", (job_id,))
    return {"slowest": rows, "by_program": by_source}


async def text(level=None, source=None, job_id=None, q=None, limit=20000) -> str:
    where, args = _where(level, source, job_id, q)
    rows = await asyncio.to_thread(_query, f"SELECT * FROM log{where} ORDER BY id DESC LIMIT ?", args + (limit,))
    out = []
    for r in reversed(rows):
        job = f" [job {r['job_id']} {r['job_title']}]" if r["job_id"] else ""
        dur = f" ({_dur(r['duration_ms'])})" if r["duration_ms"] is not None else ""
        out.append(f"{r['ts']} {r['level'].upper():7} {r['source']}{job}: {r['message']}{dur}")
        if r.get("detail") and r["level"] in ("warning", "error"):
            out.append("    " + r["detail"].replace("\n", "\n    "))
    return "\n".join(out) + "\n"


def size_bytes() -> int:
    return sum(p.stat().st_size for p in LOG_DB.parent.glob(LOG_DB.name + "*") if p.exists()) if LOG_DB.exists() else 0


os.environ.setdefault("PYTHONUNBUFFERED", "1")
