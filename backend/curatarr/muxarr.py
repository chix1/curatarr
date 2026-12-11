"""Run Muxarr on one title and follow it to the end.

Muxarr has no "process this file" endpoint, but it accepts the same webhook Radarr and
Sonarr send on import. Curatarr sends that for the chosen title, then follows the
conversion through Muxarr's /api/conversions and, when it's done, reads the file again and
asks Plex to analyze it.
"""
import asyncio
from pathlib import Path

from . import db, events, jobs, library, scanner
from .clients import ServiceError, client_for

DONE_STATES = {"completed", "failed", "skipped", "cancelled", "canceled", "error"}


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
    for i in ids:
        for f in await db.fetchall("SELECT * FROM media_file WHERE item_id=?", (i,)):
            await scanner.probe_file(f, mappings, force=True, job_id=job.id)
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
