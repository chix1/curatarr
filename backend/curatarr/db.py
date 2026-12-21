"""SQLite storage. One file in the config volume, WAL mode, a single shared connection."""
import asyncio
import json
import os
from pathlib import Path

import aiosqlite

CONFIG_DIR = Path(os.environ.get("CURATARR_CONFIG", "/config"))
DB_PATH = CONFIG_DIR / "curatarr.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS setting (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS connection (
    id        INTEGER PRIMARY KEY,
    kind      TEXT NOT NULL,            -- plex | radarr | sonarr | bazarr | posterizarr
    name      TEXT NOT NULL,
    url       TEXT NOT NULL,
    api_key   TEXT NOT NULL DEFAULT '',
    enabled   INTEGER NOT NULL DEFAULT 1,
    status    TEXT,                     -- ok | error | null (untested)
    status_message TEXT,
    checked_at TEXT
);

CREATE TABLE IF NOT EXISTS item (
    id            INTEGER PRIMARY KEY,
    kind          TEXT NOT NULL,        -- movie | show | episode
    parent_id     INTEGER REFERENCES item(id) ON DELETE CASCADE,
    title         TEXT NOT NULL,
    sort_title    TEXT,
    year          INTEGER,
    season        INTEGER,
    episode       INTEGER,
    summary       TEXT,
    plex_key      TEXT UNIQUE,
    plex_section  TEXT,
    plex_thumb    TEXT,
    plex_art      TEXT,
    plex_guid     TEXT,
    plex_matched  INTEGER NOT NULL DEFAULT 1,
    tmdb_id       TEXT,
    imdb_id       TEXT,
    tvdb_id       TEXT,
    arr_id        INTEGER,              -- radarr movie id or sonarr series id
    arr_episode_id INTEGER,
    arr_monitored INTEGER,
    arr_path      TEXT,
    arr_quality   TEXT,
    meta          TEXT NOT NULL DEFAULT '{}',   -- genres, rating, studio, content rating ...
    added_at      TEXT,
    updated_at    TEXT NOT NULL DEFAULT (datetime('now')),
    seen_sync     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS item_kind ON item(kind, sort_title);
CREATE INDEX IF NOT EXISTS item_parent ON item(parent_id, season, episode);
CREATE INDEX IF NOT EXISTS item_tmdb ON item(tmdb_id);
CREATE INDEX IF NOT EXISTS item_tvdb ON item(tvdb_id);

CREATE TABLE IF NOT EXISTS media_file (
    id          INTEGER PRIMARY KEY,
    item_id     INTEGER NOT NULL REFERENCES item(id) ON DELETE CASCADE,
    plex_path   TEXT NOT NULL,
    local_path  TEXT,
    size        INTEGER,
    plex_size   INTEGER,                 -- size as Plex reports it; a change means "read me again"
    nlink       INTEGER,                 -- hard link count; >1 means a torrent client still shares the file
    fix_note    TEXT,                    -- outcome of an earlier fix attempt that must not be retried
    source      TEXT,                    -- plex | ffprobe: where the track info came from
    video_codec TEXT, resolution TEXT, dynamic_range TEXT, audio_best TEXT,
    audio_langs TEXT NOT NULL DEFAULT ',', sub_all_langs TEXT NOT NULL DEFAULT ',',
    mtime       REAL,
    container   TEXT,
    duration    REAL,
    video       TEXT,                    -- json: codec, width, height, hdr, bitrate ...
    audio       TEXT,                    -- json list
    subtitles   TEXT,                    -- json list, embedded
    sidecars    TEXT,                    -- json list, external files
    sub_langs   TEXT NOT NULL DEFAULT ',', -- ",sv,en," full subtitles present (embedded or external)
    probe_status TEXT,                   -- null | ok | error | missing
    probe_error TEXT,
    probed_at   TEXT,
    UNIQUE(item_id, plex_path)
);

CREATE TABLE IF NOT EXISTS activity (
    id       INTEGER PRIMARY KEY,
    ts       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    level    TEXT NOT NULL,             -- info | success | warning | error
    source   TEXT NOT NULL,             -- plex | radarr | ... | curatarr
    item_id  INTEGER,
    job_id   INTEGER,
    message  TEXT NOT NULL,
    detail   TEXT
);
CREATE INDEX IF NOT EXISTS activity_item ON activity(item_id, id);

-- Everything Radarr/Sonarr know about, for comparing with Plex (Unmatched).
CREATE TABLE IF NOT EXISTS arr_item (
    id          INTEGER PRIMARY KEY,
    conn_id     INTEGER NOT NULL,
    kind        TEXT NOT NULL,            -- movie | series | folder
    arr_id      INTEGER,
    title       TEXT,
    year        INTEGER,
    tmdb_id     TEXT,
    imdb_id     TEXT,
    tvdb_id     TEXT,
    title_slug  TEXT,
    path        TEXT,
    file_path   TEXT,
    file_count  INTEGER NOT NULL DEFAULT 0,
    size        INTEGER,
    monitored   INTEGER
);
CREATE INDEX IF NOT EXISTS arr_item_conn ON arr_item(conn_id, kind);

-- Ids from Plex libraries that are excluded from curation, so they don't show up as missing.
CREATE TABLE IF NOT EXISTS plex_other (
    plex_key  TEXT PRIMARY KEY,
    section   TEXT NOT NULL,
    kind      TEXT NOT NULL,
    title     TEXT,
    year      INTEGER,
    tmdb_id   TEXT,
    imdb_id   TEXT,
    tvdb_id   TEXT
);

CREATE TABLE IF NOT EXISTS unmatched_ignore (
    key        TEXT PRIMARY KEY,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS job (
    id         INTEGER PRIMARY KEY,
    kind       TEXT NOT NULL,
    title      TEXT NOT NULL,
    status     TEXT NOT NULL,           -- queued | running | done | failed | cancelled
    progress   REAL NOT NULL DEFAULT 0,
    total      INTEGER,
    done       INTEGER NOT NULL DEFAULT 0,
    message    TEXT,
    item_id    INTEGER,
    automation_id INTEGER,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    started_at TEXT,
    finished_at TEXT
);
"""

DEFAULT_SETTINGS = {
    "path_mappings": [],               # [{"from": "/data/movies", "to": "/media/movies"}]
    "subtitle_languages": ["sv", "en"],
    "sync_interval_hours": 6,
    "scan_workers": 2,
    "plex_excluded_sections": [],      # Plex library keys left out of curation
    "verify_batch_size": 300,          # files checked against the disk per "Verify a batch" run
    "embedded_batch_size": 20,         # files whose embedded subtitles are read per nightly batch
    "subtitle_trash_days": 30,
    "log_retention_days": 14,
    "cleanup_favourites": {"stars": 4.0, "tags": ["keep"]},
    "curate": {"enabled": False, "window_start": "01:00", "window_end": "07:00", "batch": 50,
               "bazarr_search": True, "replace_damaged": False, "better_search": False, "better_per_night": 20, "smaller_search": False,
               "weaker_matches": True, "finish": "ask"},          # Logs page: lines older than this are removed
    "subtitle_autofix": {"max_offset_s": 120.0, "max_ads": 10, "min_kept_pct": 60, "max_other_pct": 2, "use_audio": True, "batch": 200},         # removed subtitle files are kept in /config/trash this long
}

_db: aiosqlite.Connection | None = None


async def _drop_shrink(conn: aiosqlite.Connection) -> None:
    """AV1 shrinking was removed (0.37). Its proposals leave the Fixes page; "Look for smaller releases",
    which lived in its settings, moves to Curate. Its tables stay, so originals it kept beside shrunk
    files (name.curatarr-orig) can still be traced."""
    await conn.execute("DELETE FROM title_finding WHERE code='size:shrink'")
    cur = await conn.execute("SELECT value FROM setting WHERE key='shrink'")
    row = await cur.fetchone()
    if row:
        old = json.loads(row[0] or "{}")
        cur = await conn.execute("SELECT value FROM setting WHERE key='curate'")
        cr = await cur.fetchone()
        curate = json.loads(cr[0]) if cr and cr[0] else {}
        if old.get("smaller_releases") and "smaller_search" not in curate:
            curate["smaller_search"] = True
            await conn.execute("INSERT INTO setting (key, value) VALUES ('curate', ?) "
                               "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(curate),))
        await conn.execute("DELETE FROM setting WHERE key='shrink'")


async def _goal_upgrade(conn: aiosqlite.Connection) -> None:
    """0.38 judges titles by the goal (files next to the video), which an embedded track used to pass.
    Every title goes through the subtitle and track stages once more. Subtitles you had approved get
    their pin the first time Curate sees them."""
    cur = await conn.execute("SELECT 1 FROM setting WHERE key='goal_since'")
    if await cur.fetchone():
        return
    await conn.execute("DELETE FROM curate_state WHERE stage IN ('subtitles','tracks','verify')")
    await conn.execute("INSERT INTO setting (key, value) VALUES ('goal_since', '\"0.38\"')")


_write_lock = asyncio.Lock()


async def connect() -> aiosqlite.Connection:
    global _db
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    _db = await aiosqlite.connect(DB_PATH)
    _db.row_factory = aiosqlite.Row
    await _db.execute("PRAGMA journal_mode=WAL")
    await _db.execute("PRAGMA foreign_keys=ON")
    await _db.executescript(SCHEMA)
    await _migrate(_db)
    from . import subtitles
    await _db.executescript(subtitles.SCHEMA)
    await subtitles.migrate(_db)
    from . import subfix
    await _db.executescript(subfix.SCHEMA)
    await subfix.migrate(_db)
    from . import subclean
    await _db.executescript(subclean.SCHEMA)
    from . import subembed
    await _db.executescript(subembed.SCHEMA)
    from . import versions, goal
    await _db.executescript(versions.SCHEMA)
    await _db.executescript(goal.SCHEMA)
    from . import final
    await _db.executescript(final.SCHEMA)
    from . import muxarr
    await _db.executescript(muxarr.SCHEMA)
    from . import cleanup
    await _db.executescript(cleanup.SCHEMA)
    from . import damaged
    await _db.executescript(damaged.SCHEMA)
    from . import curate
    await _db.executescript(curate.SCHEMA)
    from . import inbox
    await _db.executescript(inbox.FINDINGS_SCHEMA)
    from . import better
    await _db.executescript(better.SCHEMA)
    from . import watch
    await _db.executescript(watch.SCHEMA)
    await _drop_shrink(_db)
    await _goal_upgrade(_db)
    from . import metadata
    await _db.executescript(metadata.FILL_SCHEMA)
    await damaged.migrate(_db)
    # Jobs that were running when the container stopped cannot still be running.
    await _db.execute("UPDATE job SET status='failed', message='Interrupted by restart', "
                      "finished_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE status IN ('queued','running','paused')")
    await _db.commit()
    return _db


async def _migrate(conn):
    """Add columns introduced after a database was created."""
    async with conn.execute("PRAGMA table_info(media_file)") as cur:
        cols = {r[1] for r in await cur.fetchall()}
    if "plex_size" not in cols:
        await conn.execute("ALTER TABLE media_file ADD COLUMN plex_size INTEGER")
    if "nlink" not in cols:
        await conn.execute("ALTER TABLE media_file ADD COLUMN nlink INTEGER")
    async with conn.execute("PRAGMA table_info(item)") as cur:
        item_cols = {r[1] for r in await cur.fetchall()}
    for col in ("arr_conn_id", "arr_cf_score", "arr_cf_min", "arr_cf_cutoff", "arr_profile_id"):
        if col not in item_cols:
            await conn.execute(f"ALTER TABLE item ADD COLUMN {col} INTEGER")
    if "arr_cf" not in item_cols:
        await conn.execute("ALTER TABLE item ADD COLUMN arr_cf TEXT")
    if "arr_meta" not in item_cols:
        await conn.execute("ALTER TABLE item ADD COLUMN arr_meta TEXT")   # ratings, votes, dates, tags … for clean-up rules
    async with conn.execute("PRAGMA table_info(job)") as cur:
        job_cols = {r[1] for r in await cur.fetchall()}
    if "automation_id" not in job_cols:
        await conn.execute("ALTER TABLE job ADD COLUMN automation_id INTEGER")
    if "fix_note" not in cols:
        await conn.execute("ALTER TABLE media_file ADD COLUMN fix_note TEXT")
    for col, decl in (("verified_at", "TEXT"), ("source", "TEXT"), ("video_codec", "TEXT"), ("resolution", "TEXT"), ("dynamic_range", "TEXT"),
                      ("audio_best", "TEXT"), ("audio_langs", "TEXT NOT NULL DEFAULT ','"),
                      ("sub_all_langs", "TEXT NOT NULL DEFAULT ','"), ("subs_sig", "TEXT"), ("subs_checked_at", "TEXT")):
        if col not in cols:
            await conn.execute(f"ALTER TABLE media_file ADD COLUMN {col} {decl}")


async def close():
    if _db:
        await _db.close()


def db() -> aiosqlite.Connection:
    assert _db is not None, "database not connected"
    return _db


async def fetchall(sql, params=()):
    async with db().execute(sql, params) as cur:
        return [dict(r) for r in await cur.fetchall()]


async def fetchone(sql, params=()):
    async with db().execute(sql, params) as cur:
        row = await cur.fetchone()
        return dict(row) if row else None


async def execute(sql, params=()):
    async with _write_lock:
        cur = await db().execute(sql, params)
        await db().commit()
        return cur.lastrowid


async def execute_nocommit(sql, params=()):
    """For bulk imports: the caller commits with commit() once per batch."""
    cur = await db().execute(sql, params)
    return cur.lastrowid


async def commit():
    async with _write_lock:
        await db().commit()


async def executemany(statements):
    """Run several (sql, params) in one transaction."""
    async with _write_lock:
        for sql, params in statements:
            await db().execute(sql, params)
        await db().commit()


async def get_setting(key):
    row = await fetchone("SELECT value FROM setting WHERE key=?", (key,))
    return json.loads(row["value"]) if row else DEFAULT_SETTINGS.get(key)


async def all_settings():
    rows = await fetchall("SELECT key, value FROM setting")
    out = dict(DEFAULT_SETTINGS)
    out.update({r["key"]: json.loads(r["value"]) for r in rows})
    return out


async def set_setting(key, value):
    await execute("INSERT INTO setting(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  (key, json.dumps(value)))
