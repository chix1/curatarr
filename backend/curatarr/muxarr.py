"""Muxarr: run it on one title, follow it, and hear back from it.

Muxarr has no "process this file" endpoint, but it accepts the same webhook Radarr and
Sonarr send on import. Curatarr sends that for the chosen title, then follows the
conversion through Muxarr's /api/conversions and, when it's done, reads the file again and
asks Plex to analyze it.

Muxarr can also notify Curatarr itself (Muxarr → Settings → Notifications → Webhook, pointing at
/api/webhooks/muxarr): a finished file is read again right away, and a failure is recorded with
Muxarr's error line. Muxarr's API has no log per conversion, so the full log (info and error
lines) is read from a copy of Muxarr's own database when its appdata folder is mounted into
Curatarr read-only (default /muxarr); Muxarr's file is never opened for writing.
"""
import asyncio
import os
import re
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import db, events, jobs, library, scanner
from .clients import ServiceError, client_for

DONE_STATES = {"completed", "failed", "skipped", "cancelled", "canceled", "error"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS muxarr_event (
    id            INTEGER PRIMARY KEY,
    at            TEXT NOT NULL,
    event         TEXT NOT NULL,             -- Started | Completed | Failed | Unneeded | QueueFinished | Test
    file_name     TEXT,
    file_path     TEXT,
    item_id       INTEGER,
    error         TEXT,
    via           TEXT NOT NULL              -- webhook | api
);
CREATE INDEX IF NOT EXISTS muxarr_event_file ON muxarr_event(file_name);
"""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


async def _rows_for(name: str) -> list[dict]:
    return [r for r in await db.fetchall("SELECT * FROM media_file WHERE plex_path LIKE ?", (f"%{name}",))
            if Path(r["plex_path"]).name == name]


async def _reread(job: jobs.Job | None, rows: list[dict]):
    """Read changed files again (tracks and subtitle list) and have Plex analyze and refresh them."""
    from . import fixes, subtitles
    mappings = await db.get_setting("path_mappings")
    for r in rows:
        await scanner.probe_file(r, mappings, force=True, job_id=job.id if job else None)
        await db.commit()
        f = await db.fetchone("SELECT * FROM media_file WHERE id=?", (r["id"],))
        await subtitles.inventory_file(f, mappings, force=True, job_id=job.id if job else None)
        await db.commit()
        if job:
            await job.advance(message=Path(r["plex_path"]).name)
    scanner.plex_stale.difference_update({r["item_id"] for r in rows})
    await fixes.tell_plex({r["item_id"] for r in rows}, job.id if job else None)
    for i in {r["item_id"] for r in rows}:
        events.item_changed(i)


PATH_IN_TEXT = re.compile(r"(/[^\n]+?\.(?:mkv|mp4|m4v|avi|ts|mov|webm))\b", re.I)


def path_in(text: str | None) -> str | None:
    """The media file path a Muxarr message mentions ("…while processing /data/…/file.mkv. Error: …")."""
    m = PATH_IN_TEXT.search(text or "")
    return m.group(1) if m else None


async def _item_for(row: dict) -> int | None:
    """The title a recorded event belongs to, found from its path when the name was a display name."""
    for cand in (row.get("file_path"), path_in(row.get("error")), row.get("file_name")):
        if not cand:
            continue
        rows = await _rows_for(Path(cand).name)
        if rows:
            return rows[0]["item_id"]
    return None


async def record(event: str, name: str | None, path: str | None, error: str | None, via: str) -> int | None:
    rows = await _rows_for(name) if name else []
    item_id = rows[0]["item_id"] if rows else None
    await db.execute("INSERT INTO muxarr_event (at, event, file_name, file_path, item_id, error, via) VALUES (?,?,?,?,?,?,?)",
                     (_now(), event, name, path, item_id, error, via))
    return item_id


async def handle_webhook(body: dict) -> dict:
    """Muxarr's own Webhook notification (see the module notes)."""
    event = body.get("event") or "?"
    # Muxarr's fileName is a display name ("Show S01E02"); the file's real name is in filePath.
    path = body.get("filePath") or path_in(body.get("error"))
    name = Path(path).name if path else body.get("fileName")
    if name and "/" in name:
        name = Path(name).name
    if event == "Test":
        await events.log("muxarr", "Test notification received from Muxarr", level="success")
        return {"ok": True}
    if event == "QueueFinished":
        await events.log("muxarr", f"Muxarr: {body.get('body') or 'queue finished'}", level="info")
        return {"ok": True}
    item_id = await record(event, name, body.get("filePath"), body.get("error"), "webhook")
    if event == "Failed":
        await events.log("muxarr", f"Muxarr couldn't process {name}: {body.get('error') or 'no reason given'}",
                         level="error", item_id=item_id)
    elif event == "Completed":
        rows = await _rows_for(name) if name else []
        await events.log("muxarr", f"Muxarr finished {name} ({body.get('body') or ''}) – reading it again", level="success", item_id=item_id)
        if rows:
            async def run(job):
                await job.set_total(len(rows))
                await _reread(job, rows)
                return f"Read {name} again and told Plex"
            await jobs.start(f"muxarr-file:{rows[0]['id']}", f"Muxarr finished {name}", run, item_id=item_id, exclusive=False)
    if item_id:
        events.item_changed(item_id)
    return {"ok": True}


async def failures(limit: int = 500) -> list[dict]:
    """Files whose latest Muxarr result is a failure."""
    rows = await db.fetchall(
        "SELECT e.* FROM muxarr_event e WHERE e.event IN ('Completed','Failed') AND e.id = "
        "(SELECT max(id) FROM muxarr_event x WHERE x.file_name=e.file_name AND x.event IN ('Completed','Failed')) "
        "AND e.event='Failed' ORDER BY e.id DESC LIMIT ?", (limit,))
    out = []
    for r in rows:
        real = Path(r.get("file_path") or path_in(r.get("error")) or r["file_name"] or "").name
        if real and real != r["file_name"] and await db.fetchone(
                "SELECT 1 FROM muxarr_event WHERE file_name=? AND event='Completed' AND id > ?", (real, r["id"])):
            continue                                   # went through fine later, recorded under the real name
        if not r["item_id"]:
            r = {**r, "item_id": await _item_for(r)}
            if r["item_id"]:
                await db.execute("UPDATE muxarr_event SET item_id=? WHERE id=?", (r["item_id"], r["id"]))
        item = await db.fetchone("SELECT i.id, i.title, i.year, i.kind, i.season, i.episode, p.title AS show_title "
                                 "FROM item i LEFT JOIN item p ON p.id=i.parent_id WHERE i.id=?", (r["item_id"],)) if r["item_id"] else None
        out.append({**r, "item": item, "real_name": real})
    return out


def _db_path() -> Path:
    return Path(os.environ.get("MUXARR_DB", "/muxarr/muxarr.db"))


_copy_cache: dict = {}


def _db_copy() -> Path | None:
    """A private copy of Muxarr's database (with its write-ahead log), refreshed when it changes."""
    src = _db_path()
    if not src.exists():
        return None
    wal = src.with_name(src.name + "-wal")
    sig = (src.stat().st_mtime, src.stat().st_size, wal.stat().st_mtime if wal.exists() else 0)
    from .db import CONFIG_DIR
    dest_dir = CONFIG_DIR / "cache" / "muxarr"
    dest = dest_dir / "muxarr.db"
    if _copy_cache.get("sig") == sig and dest.exists():
        return dest
    dest_dir.mkdir(parents=True, exist_ok=True)
    for f in dest_dir.glob("muxarr.db*"):
        f.unlink()
    shutil.copy2(src, dest)
    if wal.exists():
        shutil.copy2(wal, dest.with_name("muxarr.db-wal"))
    _copy_cache["sig"] = sig
    return dest


def _read_log(name: str) -> dict | None:
    path = _db_copy()
    if not path:
        return None
    con = sqlite3.connect(str(path))
    try:
        con.row_factory = sqlite3.Row
        conv = con.execute(
            "SELECT c.Id, c.Name, c.State, c.CreatedDate FROM MediaConversion c LEFT JOIN MediaFile f ON f.Id=c.MediaFileId "
            "WHERE f.Path LIKE ? OR c.Name=? ORDER BY c.Id DESC LIMIT 1", (f"%/{name}", name)).fetchone()
        if not conv:
            return {"found": False, "lines": []}
        lines = con.execute("SELECT Timestamp, Message, IsError FROM ConversionLogEntry WHERE MediaConversionId=? ORDER BY Id",
                            (conv["Id"],)).fetchall()
        return {"found": True, "state": conv["State"], "created": conv["CreatedDate"],
                "lines": [{"at": r["Timestamp"], "error": bool(r["IsError"]), "text": r["Message"]} for r in lines]}
    finally:
        con.close()


async def _last_error(name: str) -> str | None:
    """The last error line of the file's conversion in Muxarr's log, when its database is mounted."""
    if not _db_path().exists():
        return None
    try:
        res = await asyncio.to_thread(_read_log, name)
    except sqlite3.Error:
        return None
    errs = [l["text"] for l in (res or {}).get("lines", []) if l["error"]]
    return errs[-1] if errs else None


async def log_for(name: str) -> dict:
    """Muxarr's own log of the latest conversion of this file, if its database is reachable."""
    if not _db_path().exists():
        return {"available": False, "hint": f"Mount Muxarr's appdata folder into Curatarr read-only at {_db_path().parent} to see its full log here."}
    try:
        res = await asyncio.to_thread(_read_log, name)
    except sqlite3.Error as e:
        return {"available": True, "found": False, "error": f"Couldn't read Muxarr's database: {e}", "lines": []}
    return {"available": True, **(res or {"found": False, "lines": []})}


async def _client():
    rows = await library.connections("muxarr")
    if not rows:
        raise ServiceError("No Muxarr configured. Add it under Settings → Connections.")
    return client_for(rows[0])


async def _payloads(item: dict) -> list[tuple[str, dict]]:
    """(file name, webhook payload) for every file of the title, as Radarr/Sonarr would send them."""
    if item["kind"] == "movie":
        a = await db.fetchone("SELECT * FROM arr_item WHERE kind='movie' AND arr_id=? AND tmdb_id=?",
                              (item["arr_id"], item["tmdb_id"]))
        if not a or not a["file_path"]:
            raise ServiceError("Radarr has no file for this movie, so Muxarr can't be asked to process it")
        return [(Path(a["file_path"]).name, {
            "eventType": "Download", "isUpgrade": False,
            "movie": {"id": a["arr_id"], "title": a["title"], "year": a["year"], "folderPath": a["path"],
                      "tmdbId": int(a["tmdb_id"]) if a["tmdb_id"] else None, "imdbId": a["imdb_id"]},
            "movieFile": {"path": a["file_path"], "relativePath": Path(a["file_path"]).name}})]
    show = item if item["kind"] == "show" else await db.fetchone("SELECT * FROM item WHERE id=?", (item["parent_id"],))
    a = await db.fetchone("SELECT * FROM arr_item WHERE kind='series' AND arr_id=?", (show["arr_id"],))
    if not a:
        raise ServiceError("This series isn't linked to Sonarr")
    conns = await library.connections("sonarr")
    files = []
    for conn in conns:
        if conn["id"] == a["conn_id"]:
            files = await client_for(conn).episode_files(a["arr_id"])
    if item["kind"] == "episode":
        files = [f for f in files if f.get("seasonNumber") == item["season"]
                 and Path(f.get("path", "")).name in {Path(m["plex_path"]).name for m in
                                                       await db.fetchall("SELECT plex_path FROM media_file WHERE item_id=?", (item["id"],))}]
    series = {"id": a["arr_id"], "title": a["title"], "year": a["year"], "path": a["path"],
              "tvdbId": int(a["tvdb_id"]) if a["tvdb_id"] else None}
    return [(Path(f["path"]).name, {"eventType": "Download", "isUpgrade": False, "series": series,
                                    "episodes": [{"seasonNumber": f.get("seasonNumber")}],
                                    "episodeFile": {"id": f.get("id"), "path": f["path"], "relativePath": f.get("relativePath")}})
            for f in files if f.get("path")]


async def _find_conversion(client, name: str):
    data = await client.conversions()
    for c in (data or {}).get("items", []):
        if Path(c.get("filePath") or "").name == name:
            return c
    return None


async def run_for_item(job: jobs.Job, item_id: int):
    item = await db.fetchone("SELECT * FROM item WHERE id=?", (item_id,))
    client = await _client()
    payloads = await _payloads(item)
    await job.set_total(len(payloads))
    for name, payload in payloads:
        await job.checkpoint()
        await client.webhook(payload, item_id=item_id, job_id=job.id, describe=f"Muxarr: process “{name}”")
    await job.log("muxarr", f"Sent {len(payloads)} file{'s' if len(payloads) != 1 else ''} to Muxarr; following progress",
                  item_id=item_id)
    pending = {name for name, _ in payloads}
    results = {}
    for _ in range(720):   # up to 2 hours
        await job.checkpoint()
        for name in list(pending):
            c = await _find_conversion(client, name)
            if c and (c.get("state") or "").lower() in DONE_STATES:
                pending.discard(name)
                results[name] = c
                saved = c.get("sizeDifference") or 0
                await job.log("muxarr", f"{name}: {c.get('state')}" + (f", saved {saved / 1e9:.2f} GB" if saved > 0 else ""),
                              level="success" if c.get("state", "").lower() == "completed" else "warning", item_id=item_id)
                await job.advance(message=name)
            elif c:
                await job.message(f"{name}: {c.get('state')} {c.get('progress') or 0}%")
        if not pending:
            break
        await asyncio.sleep(10)
    if pending:
        await job.log("muxarr", f"Muxarr didn't report a result for {len(pending)} file(s). They may not need any work, "
                      "or Muxarr skipped them (for example hard-linked files).", level="warning", item_id=item_id)
    # Read the changed files again and let Plex know.
    from . import fixes
    ids = [item_id] if item["kind"] != "show" else [r["id"] for r in await db.fetchall("SELECT id FROM item WHERE parent_id=?", (item_id,))]
    mappings = await db.get_setting("path_mappings")
    from . import subtitles
    for i in ids:
        for f in await db.fetchall("SELECT * FROM media_file WHERE item_id=?", (i,)):
            await scanner.probe_file(f, mappings, force=True, job_id=job.id)
            await db.commit()
            f = await db.fetchone("SELECT * FROM media_file WHERE id=?", (f["id"],))
            await subtitles.inventory_file(f, mappings, force=True, job_id=job.id)
    await db.commit()
    await fixes.tell_plex(set(ids), job.id)
    events.item_changed(item_id)
    return f"Muxarr: {len(results)} done" + (f", {len(pending)} without result" if pending else "")


async def queue_all(job: jobs.Job):
    client = await _client()
    res = await client.queue_all("any", job_id=job.id, describe="Muxarr: queue every file that needs work")
    msg = f"Muxarr queued {(res or {}).get('queued', 0)} files, skipped {(res or {}).get('skipped', 0)}"
    await job.log("muxarr", msg, level="success")
    return msg


async def pick_up_processed(job: jobs.Job):
    """Files Muxarr changed since the last check: read them again and let Plex know.

    Muxarr rewrites files without telling Plex, so Plex keeps showing tracks that are gone.
    The first run goes through Muxarr's whole history; after that only new conversions.
    """
    if not await library.connections("muxarr"):
        return "Muxarr isn't connected – nothing to do"
    client = await _client()
    last = int(await db.get_setting("muxarr_last_conversion") or 0)
    newest, done, failed, page = last, [], [], 1
    while True:
        await job.checkpoint()
        data = await client.conversions(page=page)
        items = (data or {}).get("items", [])
        for c in items:
            if (c.get("id") or 0) <= last:
                items = []
                break
            newest = max(newest, c.get("id") or 0)
            if (c.get("state") or "").lower() == "completed":
                done.append(c)
            elif (c.get("state") or "").lower() == "failed":
                failed.append(c)
        if not items or page >= (data or {}).get("totalPages", 1):
            break
        page += 1
    # Failures Muxarr didn't send a notification for: record them (the reason is in Muxarr's log)
    for c in failed:
        name = Path(c.get("filePath") or c.get("name") or "").name
        # already recorded (by Muxarr's notification) since the file last went through fine?
        if not await db.fetchone("SELECT 1 FROM muxarr_event WHERE file_name=? AND event='Failed' AND id > "
                                 "coalesce((SELECT max(id) FROM muxarr_event WHERE file_name=? AND event='Completed'), 0)", (name, name)):
            error = c.get("error") or c.get("errorMessage") or c.get("message") or await _last_error(name)
            item_id = await record("Failed", name, c.get("filePath"), error, "api")
            await job.log("muxarr", f"Muxarr couldn't process {name}", level="error", item_id=item_id)
    for c in done:
        await record("Completed", Path(c.get("filePath") or "").name, c.get("filePath"), None, "api")
    if not done:
        await db.set_setting("muxarr_last_conversion", newest)
        return "No new Muxarr conversions" + (f"; {len(failed)} failed" if failed else "")
    by_name = {}
    for r in await db.fetchall("SELECT * FROM media_file"):
        by_name.setdefault(Path(r["plex_path"]).name, []).append(r)
    rows = [r for c in done for r in by_name.get(Path(c.get("filePath") or "").name, [])]
    await job.set_total(len(rows))
    await job.log("muxarr", f"{len(done)} files processed by Muxarr{' (first run: whole history)' if not last else ''}; "
                  f"{len(rows)} found in the library – reading them again")
    await _reread(job, rows)
    await db.set_setting("muxarr_last_conversion", newest)
    events.library_changed()
    return f"Read {len(rows)} files changed by Muxarr and asked Plex to analyze and refresh them" + (f"; {len(failed)} failed" if failed else "")
