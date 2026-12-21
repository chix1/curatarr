"""Lock a movie or an episode as final: the file and its subtitles are done.

Locking asks the programs that would otherwise change it to leave it alone, through their own APIs:
- Radarr / Sonarr: the movie or episode is unmonitored, so no upgrade is searched for or grabbed
  (Radarr PUT /api/v3/movie/editor, Sonarr PUT /api/v3/episode/monitor)
- Bazarr: locked the way approving a subtitle locks it (no language profile, so no searches or
  upgrades); for an episode that covers the whole series, since Bazarr keeps profiles per series

Curatarr remembers whether it was monitored before, so unlocking puts that back, and checks every
hour that the lock still holds: a title monitored again is unmonitored again, and a file that has
changed since it was locked is flagged (the lock no longer describes what is on disk).

The checklist shown before locking says what isn't done yet; it doesn't stop you.
"""
import json
from datetime import datetime, timezone

from . import db, events, jobs, library
from .clients import client_for

SCHEMA = """
CREATE TABLE IF NOT EXISTS final_lock (
    item_id           INTEGER PRIMARY KEY,
    locked_at         TEXT NOT NULL,
    arr_was_monitored INTEGER,               -- null: not in Radarr/Sonarr
    files             TEXT,                  -- json [{id, size, mtime}] at the time of locking
    state             TEXT NOT NULL DEFAULT 'ok',   -- ok | changed
    note              TEXT,
    checked_at        TEXT
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


async def _arr(item: dict):
    """(client, kind, id) for Radarr movie or Sonarr episode, or None."""
    if item["kind"] == "movie":
        conn_id, arr_id = item.get("arr_conn_id"), item.get("arr_id")
        kind = "radarr"
    elif item["kind"] == "episode":
        parent = await db.fetchone("SELECT arr_conn_id FROM item WHERE id=?", (item["parent_id"],))
        conn_id, arr_id = (parent or {}).get("arr_conn_id"), item.get("arr_episode_id")
        kind = "sonarr"
    else:
        return None
    if not arr_id:
        return None
    conns = await library.connections(kind)
    conn = next((c for c in conns if c["id"] == conn_id), conns[0] if conns else None)
    return (client_for(conn), kind, arr_id) if conn else None


async def _monitored(client, kind: str, arr_id: int) -> bool | None:
    if kind == "radarr":
        m = await client.get(f"/api/v3/movie/{arr_id}")
    else:
        m = await client.get(f"/api/v3/episode/{arr_id}")
    return bool((m or {}).get("monitored")) if m else None


async def _set_monitored(client, kind: str, arr_id: int, value: bool, item_id: int, job_id=None):
    what = "monitor" if value else "unmonitor"
    if kind == "radarr":
        await client.request("PUT", "/api/v3/movie/editor", json={"movieIds": [arr_id], "monitored": value}, log=True,
                             item_id=item_id, job_id=job_id, describe=f"Radarr: {what}")
    else:
        await client.request("PUT", "/api/v3/episode/monitor", json={"episodeIds": [arr_id], "monitored": value}, log=True,
                             item_id=item_id, job_id=job_id, describe=f"Sonarr: {what} episode")
    await db.execute("UPDATE item SET arr_monitored=? WHERE id=?", (int(value), item_id))


async def _files(item_id: int) -> list[dict]:
    return [{"id": f["id"], "size": f["size"], "mtime": f.get("mtime")}
            for f in await db.fetchall("SELECT id, size, mtime FROM media_file WHERE item_id=? ORDER BY id", (item_id,))]


async def checklist(item_id: int) -> dict:
    from . import bazarr, subclean, subembed, subfix
    item = await db.fetchone("SELECT * FROM item WHERE id=?", (item_id,))
    if not item or item["kind"] not in ("movie", "episode"):
        raise LookupError("Only a movie or an episode can be locked")
    checks = []
    files = await db.fetchall("SELECT * FROM media_file WHERE item_id=?", (item_id,))
    checks.append({"key": "file", "label": "Video file read", "ok": bool(files) and all(f["probe_status"] == "ok" for f in files),
                   "detail": None if files else "No file"})
    rows = await subfix._subs_of(item_id)
    wanted = await db.get_setting("subtitle_languages") or ["sv", "en"]
    p = subfix.plan(rows, wanted)
    by_id = {r["id"]: r for r in rows}
    for lang in wanted:
        w = by_id.get((p["slots"].get(lang) or {}).get("winner"))
        ok = bool(w and w.get("approved_at"))
        checks.append({"key": f"sub_{lang}", "label": f"{lang.upper()} subtitle approved", "ok": ok,
                       "detail": None if ok else ("Missing" if not w else f"Not approved yet (score {w['score']})" if w["score"] is not None else "Not approved yet")})
    extra = await subclean.candidates(item_id)
    checks.append({"key": "extras", "label": "No extra subtitle files", "ok": not extra["external"],
                   "detail": f"{len(extra['external'])} left" if extra["external"] else None})
    emb = await subembed.candidates(item_id)
    n_emb = sum(len(f["tracks"]) for f in emb)
    checks.append({"key": "embedded", "label": "No replaced embedded tracks", "ok": n_emb == 0,
                   "detail": f"{n_emb} still in the video file" if n_emb else None})
    pending = await db.fetchone("SELECT count(*) AS n FROM subfix WHERE item_id=? AND status='pending' AND "
                                "(message IS NULL OR message != 'Nothing to change')", (item_id,))
    checks.append({"key": "proposals", "label": "No open proposals", "ok": pending["n"] == 0,
                   "detail": f"{pending['n']} waiting" if pending["n"] else None})
    try:
        st = await bazarr.status(item_id)
        bz = st.get("state") if st.get("known") else "unknown"
    except Exception:  # noqa: BLE001
        bz = "not connected"
    arr = await _arr(item)
    lock = await db.fetchone("SELECT * FROM final_lock WHERE item_id=?", (item_id,))
    return {"item_id": item_id, "kind": item["kind"], "checks": checks, "done": all(c["ok"] for c in checks),
            "arr": {"kind": arr[1], "monitored": bool(item.get("arr_monitored"))} if arr else None,
            "bazarr": bz, "lock": {**lock, "files": json.loads(lock["files"] or "[]")} if lock else None}


async def lock(item_id: int, job_id=None) -> dict:
    from . import bazarr
    item = await db.fetchone("SELECT * FROM item WHERE id=?", (item_id,))
    if not item or item["kind"] not in ("movie", "episode"):
        raise LookupError("Only a movie or an episode can be locked")
    notes = []
    was = None
    arr = await _arr(item)
    if arr:
        client, kind, arr_id = arr
        was = await _monitored(client, kind, arr_id)
        if was:
            await _set_monitored(client, kind, arr_id, False, item_id, job_id)
        notes.append(f"{'Radarr' if kind == 'radarr' else 'Sonarr'}: unmonitored" + ("" if was else " (already)"))
    else:
        notes.append(f"Not in {'Radarr' if item['kind'] == 'movie' else 'Sonarr'}")
    try:
        await bazarr.lock(item_id, reason="locked as final")
        notes.append("Bazarr: locked" + (" (the whole series)" if item["kind"] == "episode" else ""))
    except Exception as e:  # noqa: BLE001 - Bazarr is optional
        notes.append(f"Bazarr: {e}")
    await db.execute("INSERT INTO final_lock (item_id, locked_at, arr_was_monitored, files, state, note, checked_at) "
                     "VALUES (?,?,?,?, 'ok', NULL, ?) ON CONFLICT(item_id) DO UPDATE SET locked_at=excluded.locked_at, "
                     "arr_was_monitored=COALESCE(final_lock.arr_was_monitored, excluded.arr_was_monitored), files=excluded.files, "
                     "state='ok', note=NULL, checked_at=excluded.checked_at",
                     (item_id, _now(), None if was is None else int(was), json.dumps(await _files(item_id)), _now()))
    await events.log("final", f"Locked “{item['title']}” as final – " + "; ".join(notes), level="success", item_id=item_id, job_id=job_id)
    events.item_changed(item_id)
    from . import goal, inbox
    await goal.refresh(item_id)
    await inbox.drop_finding(item_id, "replace:better")        # approved: no upgrade proposals any more
    await db.execute("UPDATE better_check SET found=NULL WHERE item_id=?", (item_id,))
    return {"locked": True, "notes": notes}


async def unlock(item_id: int) -> dict:
    row = await db.fetchone("SELECT * FROM final_lock WHERE item_id=?", (item_id,))
    if not row:
        raise LookupError("Not locked")
    item = await db.fetchone("SELECT * FROM item WHERE id=?", (item_id,))
    notes = []
    arr = await _arr(item)
    if arr and row["arr_was_monitored"]:
        client, kind, arr_id = arr
        await _set_monitored(client, kind, arr_id, True, item_id)
        notes.append(f"{'Radarr' if kind == 'radarr' else 'Sonarr'}: monitored again")
    notes.append("Bazarr stays locked while a subtitle is approved; unlock it in the Bazarr panel if you want it to search again")
    await db.execute("DELETE FROM final_lock WHERE item_id=?", (item_id,))
    await events.log("final", f"Unlocked “{item['title']}” – " + "; ".join(notes), item_id=item_id)
    from . import goal
    await goal.refresh(item_id)
    events.item_changed(item_id)
    return {"locked": False, "notes": notes}


async def lock_series(job: jobs.Job, show_id: int, only_done: bool = True) -> str:
    eps = await db.fetchall("SELECT id, title, season, episode FROM item WHERE parent_id=? AND kind='episode' ORDER BY season, episode", (show_id,))
    await job.set_total(len(eps))
    locked = skipped = 0
    for e in eps:
        await job.checkpoint()
        if await db.fetchone("SELECT 1 FROM final_lock WHERE item_id=?", (e["id"],)):
            await job.advance()
            continue
        c = await checklist(e["id"])
        if only_done and not c["done"]:
            skipped += 1
        else:
            await lock(e["id"], job.id)
            locked += 1
        await job.advance(message=f"S{e['season']:02d}E{e['episode']:02d}")
    return f"Locked {locked} episodes" + (f"; {skipped} not done yet" if skipped else "")


async def verify(job: jobs.Job) -> str:
    """Every locked title: still unmonitored, and the file unchanged since it was locked."""
    rows = await db.fetchall("SELECT f.*, i.title FROM final_lock f JOIN item i ON i.id=f.item_id")
    await job.set_total(len(rows))
    fixed = changed = 0
    for r in rows:
        await job.checkpoint()
        item = await db.fetchone("SELECT * FROM item WHERE id=?", (r["item_id"],))
        arr = await _arr(item)
        if arr:
            client, kind, arr_id = arr
            try:
                if await _monitored(client, kind, arr_id):
                    await _set_monitored(client, kind, arr_id, False, r["item_id"], job.id)
                    fixed += 1
                    await job.log("final", f"“{r['title']}” was monitored again in {'Radarr' if kind == 'radarr' else 'Sonarr'}; "
                                  "unmonitored it (locked as final)", level="warning", item_id=r["item_id"])
            except Exception as e:  # noqa: BLE001
                await job.log("final", f"Could not check “{r['title']}”: {e}", level="error", item_id=r["item_id"])
        then = {f["id"]: (f["size"], f["mtime"]) for f in json.loads(r["files"] or "[]")}
        now = {f["id"]: (f["size"], f["mtime"]) for f in await _files(r["item_id"])}
        if then != now and r["state"] != "changed":
            changed += 1
            await db.execute("UPDATE final_lock SET state='changed', note=? WHERE item_id=?",
                             ("The file changed after it was locked", r["item_id"]))
            await job.log("final", f"“{r['title']}”: the file changed after it was locked as final; check it and lock again",
                          level="warning", item_id=r["item_id"])
            events.item_changed(r["item_id"])
        await db.execute("UPDATE final_lock SET checked_at=? WHERE item_id=?", (_now(), r["item_id"]))
        await job.advance()
    return f"Final locks: {len(rows)} checked" + (f", {fixed} unmonitored again" if fixed else "") + (f", {changed} changed" if changed else "")
