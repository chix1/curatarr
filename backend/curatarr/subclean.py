"""Remove the external subtitle files a title doesn't need, so one Swedish and one English remain.

Which file stays is decided by subfix.plan (the "winner" of each language). Every other external
file of a language gets a reason and a "ready" flag:

- duplicate / SDH copy (85 % or more the same text as the winner): ready when the winner is
  readable and checked (status ok), since nothing is lost.
- forced, alternative (different text), image: ready only when the winner is approved, since then
  you have said the one that stays is good.
- languages you don't keep: always ready.

Removal goes through Bazarr's own API when the title is in Bazarr: Bazarr deletes the file, records
it in its history and tells Plex, and it won't treat the file as missing. Before that, Curatarr
copies the file into /config/trash so it can be put back. Without Bazarr, Curatarr moves the file
itself. Embedded tracks are handled by subembed (rewriting the MKV file).
"""
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import db, events, jobs
from .paths import map_path

SCHEMA = """
CREATE TABLE IF NOT EXISTS subtitle_trash (
    id            INTEGER PRIMARY KEY,
    item_id       INTEGER NOT NULL,
    media_file_id INTEGER NOT NULL,
    name          TEXT NOT NULL,             -- file name next to the video
    original_path TEXT NOT NULL,
    trash_path    TEXT NOT NULL,
    language      TEXT,
    role          TEXT,
    reason        TEXT,
    via           TEXT,                      -- bazarr | curatarr
    removed_at    TEXT NOT NULL,
    restored_at   TEXT,
    purged_at     TEXT
);
CREATE INDEX IF NOT EXISTS subtitle_trash_item ON subtitle_trash(item_id);
"""

ROLE_REASON = {
    "duplicate": "Same text as the one that stays",
    "sdh_copy": "SDH copy of the one that stays",
    "forced": "Forced; a regular subtitle stays",
    "alternative": "Another version; the approved one stays",
    "image": "Image subtitle; a text subtitle stays",
    "unwanted": "Language you don't keep",
}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _trash_root() -> Path:
    from .db import CONFIG_DIR
    return CONFIG_DIR / "trash" / "subtitles"


async def _video(media_file_id: int) -> Path | None:
    f = await db.fetchone("SELECT * FROM media_file WHERE id=?", (media_file_id,))
    if not f:
        return None
    local = f.get("local_path") or map_path(f["plex_path"], await db.get_setting("path_mappings"))
    return Path(local) if local else None


async def candidates(item_id: int) -> dict:
    """What can go for one title, and what stays."""
    from . import subfix
    rows = await subfix._subs_of(item_id)
    wanted = await db.get_setting("subtitle_languages") or ["sv", "en"]
    p = subfix.plan(rows, wanted)
    by_id = {r["id"]: r for r in rows}
    # A file you put back from the trash stays: it is never removed again automatically.
    kept = {(r["media_file_id"], r["name"]) for r in await db.fetchall(
        "SELECT media_file_id, name FROM subtitle_trash WHERE item_id=? AND restored_at IS NOT NULL", (item_id,))}
    out, embedded = [], []
    for r in rows:
        info = p["roles"].get(r["id"]) or {}
        role = info.get("role")
        if role in (None, "winner"):
            continue
        slot = p["slots"].get(info.get("slot")) or {}
        winner = by_id.get(slot.get("winner"))
        entry = {"subtitle_id": r["id"], "kind": r["kind"], "name": r["ref"] if r["kind"] == "external" else (r.get("title") or f"Track {int(r['ref']) + 1}"),
                 "language": r["language"], "role": role, "reason": ROLE_REASON.get(role, role),
                 "same_as_winner": info.get("same_as_winner"), "media_file_id": r["media_file_id"],
                 "keeps": winner and role != "unwanted" and (winner["ref"] if winner["kind"] == "external" else f"embedded track {int(winner['ref']) + 1}")}
        if r["kind"] != "external":
            entry["ready"] = False
            entry["why_not"] = "Inside the video file: removed under Embedded tracks once the external one is approved"
            embedded.append(entry)
            continue
        if (r["media_file_id"], r["ref"]) in kept:
            ready, why = False, "You put this back from the trash, so it stays"
        elif role == "unwanted":
            ready, why = True, None
        elif not winner:
            ready, why = False, "No subtitle stays for this language"
        elif role in ("duplicate", "sdh_copy"):
            ready = winner["status"] == "ok"
            why = None if ready else "The one that stays hasn't been read and checked yet"
        elif role == "unread":
            ready, why = False, "Not read yet"
        else:
            ready = bool(winner.get("approved_at"))
            why = None if ready else "Approve the one that stays first"
        entry["ready"], entry["why_not"] = ready, why
        out.append(entry)
    trash = await db.fetchall("SELECT id, name, language, role, reason, via, removed_at FROM subtitle_trash "
                              "WHERE item_id=? AND restored_at IS NULL AND purged_at IS NULL ORDER BY id DESC", (item_id,))
    return {"external": out, "embedded": embedded, "trash": trash,
            "ready": sum(1 for e in out if e["ready"])}


async def _bazarr_path(client, t: dict, name: str) -> dict | None:
    """Bazarr's own record of the file: its path as Bazarr sees it, language, forced and HI."""
    from . import bazarr
    if t["kind"] == "movie":
        info = bazarr._first(await client.get("/api/movies", params={"radarrid[]": t["radarr_id"]}))
    else:
        info = bazarr._first(await client.get("/api/episodes", params={"episodeid[]": t["episode_id"]}))
    for s in (info or {}).get("subtitles") or []:
        if s.get("path") and Path(s["path"]).name == name:
            return s
    return None


async def _remove_one(job: jobs.Job | None, item_id: int, sub: dict, entry: dict) -> str:
    from . import bazarr
    video = await _video(sub["media_file_id"])
    if not video:
        raise LookupError("The video file is not reachable inside the container")
    path = video.parent / sub["ref"]
    if not path.exists():
        await db.execute("DELETE FROM subtitle WHERE id=?", (sub["id"],))
        return f"{sub['ref']} was already gone"
    from . import versions
    if path.suffix.lower() in (".srt", ".ass", ".ssa", ".vtt"):
        await versions.keep_file(item_id, path)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    dest = _trash_root() / str(item_id) / stamp / sub["ref"]
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, dest)

    via, note = "curatarr", ""
    try:
        t = await bazarr._target(item_id)
        client = await bazarr._client()
        if t["kind"] in ("movie", "episode"):
            rec = await _bazarr_path(client, t, sub["ref"])
            if rec:
                form = {"language": rec.get("code2") or sub["language"],
                        "forced": str(bool(str(rec.get("forced")).lower() == "true")).lower(),
                        "hi": str(bool(str(rec.get("hi")).lower() == "true")).lower(), "path": rec["path"]}
                if t["kind"] == "movie":
                    form["radarrid"] = t["radarr_id"]
                    await client.request("DELETE", "/api/movies/subtitles", data=form, log=True, item_id=item_id,
                                         job_id=job.id if job else None, describe=f"Bazarr: delete “{sub['ref']}”")
                else:
                    form.update({"seriesid": t["series_id"], "episodeid": t["episode_id"]})
                    await client.request("DELETE", "/api/episodes/subtitles", data=form, log=True, item_id=item_id,
                                         job_id=job.id if job else None, describe=f"Bazarr: delete “{sub['ref']}”")
                via = "bazarr"
            else:
                note = " (Bazarr doesn't list this file)"
    except LookupError:
        pass  # no Bazarr, or the title isn't in it
    except Exception as e:  # noqa: BLE001 - fall back to moving the file ourselves
        note = f" (Bazarr failed: {str(e)[:120]})"
    if path.exists():           # Bazarr wasn't used, or didn't remove it
        path.unlink()
        via = "curatarr"
    await db.execute("INSERT INTO subtitle_trash (item_id, media_file_id, name, original_path, trash_path, language, role, "
                     "reason, via, removed_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (item_id, sub["media_file_id"], sub["ref"], str(path), str(dest), sub["language"], entry["role"],
                      entry["reason"], via, _now()))
    await db.execute("DELETE FROM subtitle WHERE id=?", (sub["id"],))
    await db.execute("DELETE FROM subfix WHERE subtitle_id=? AND status='pending'", (sub["id"],))
    return f"Removed {sub['ref']} ({entry['reason'].lower()}) via {'Bazarr' if via == 'bazarr' else 'Curatarr'}{note}"


async def _plex_refresh(item_id: int):
    from . import library
    try:
        item = await db.fetchone("SELECT plex_key FROM item WHERE id=?", (item_id,))
        conn = await library.plex_connection()
        if item and item["plex_key"] and conn:
            from .clients.services import client_for
            await client_for(conn).request("PUT", f"/library/metadata/{item['plex_key']}/refresh")
    except Exception:  # noqa: BLE001 - Plex picks it up on its next scan anyway
        pass


async def _bazarr_wants_back(job: jobs.Job, item_id: int, removed: list[dict]):
    """After a removal: if Bazarr now lists one of those languages as missing (its profile wants, say,
    an HI or forced version), it would download it again. Say so instead of finding out later."""
    from . import bazarr
    if not removed:
        return
    try:
        st = await bazarr.status(item_id)
    except Exception:  # noqa: BLE001 - no Bazarr, nothing to warn about
        return
    if st.get("state") != "wanted":
        return
    langs = {(r["language"] or "").upper() for r in removed}
    back = [m for m in st.get("missing") or [] if m.split(" ")[0] in langs]
    if back:
        await job.log("subtitles", f"Bazarr's profile still asks for {', '.join(back)}, so it may download it again. "
                      "Lock the title in Bazarr (approve the subtitle that stays) or change the profile.",
                      level="warning", item_id=item_id)


async def remove(job: jobs.Job, item_id: int, sub_ids: list[int] | None = None) -> str:
    """Remove the given files of a title (or every ready one). Only files that are ready are touched."""
    c = await candidates(item_id)
    todo = [e for e in c["external"] if e["ready"] and (sub_ids is None or e["subtitle_id"] in sub_ids)]
    await job.set_total(len(todo))
    done = []
    for e in todo:
        await job.checkpoint()
        sub = await db.fetchone("SELECT * FROM subtitle WHERE id=?", (e["subtitle_id"],))
        if not sub:
            continue
        try:
            msg = await _remove_one(job, item_id, sub, e)
            done.append(msg)
            await job.log("subtitles", msg, level="success", item_id=item_id)
        except Exception as ex:  # noqa: BLE001
            await job.log("subtitles", f"Could not remove {sub['ref']}: {ex}", level="error", item_id=item_id)
        await job.advance(message=sub["ref"])
    if done:
        await _plex_refresh(item_id)
        await _bazarr_wants_back(job, item_id, [e for e in todo])
    events.item_changed(item_id)
    skipped = len(sub_ids or []) - len(todo) if sub_ids else 0
    return f"Removed {len(done)} subtitle file{'s' if len(done) != 1 else ''}" + (f", {skipped} not ready" if skipped > 0 else "")


async def restore(trash_id: int) -> dict:
    row = await db.fetchone("SELECT * FROM subtitle_trash WHERE id=?", (trash_id,))
    if not row or row["restored_at"] or row["purged_at"]:
        raise LookupError("Nothing to put back")
    src, dest = Path(row["trash_path"]), Path(row["original_path"])
    if not src.exists():
        raise LookupError("The copy in the trash is gone")
    if dest.exists():
        raise LookupError(f"{dest.name} exists again; remove it first")
    shutil.copy2(src, dest)
    await db.execute("UPDATE subtitle_trash SET restored_at=? WHERE id=?", (_now(), trash_id))
    src.unlink(missing_ok=True)
    from . import subfix
    await subfix._after_write(row["item_id"])   # read again, Bazarr scan-disk, Plex refresh
    events.item_changed(row["item_id"])
    return {"restored": dest.name}


async def overview() -> dict:
    """Titles with files that can go now, for the Subtitles page."""
    items = await db.fetchall("SELECT DISTINCT item_id FROM subtitle WHERE kind='external'")
    titles, ready_total, waiting_total = [], 0, 0
    for r in items:
        c = await candidates(r["item_id"])
        ready = c["ready"]
        waiting = sum(1 for e in c["external"] if not e["ready"])
        if not ready and not waiting:
            continue
        item = await db.fetchone("SELECT i.id, i.title, i.year, i.kind, i.season, i.episode, p.title AS show_title "
                                 "FROM item i LEFT JOIN item p ON p.id=i.parent_id WHERE i.id=?", (r["item_id"],))
        if not item:
            continue
        ready_total += ready
        waiting_total += waiting
        titles.append({**item, "ready": ready, "waiting": waiting,
                       "files": [{k: e[k] for k in ("name", "language", "role", "reason", "ready", "why_not")} for e in c["external"]]})
    titles.sort(key=lambda t: (-t["ready"], (t.get("show_title") or t["title"] or "").lower(), t.get("season") or 0, t.get("episode") or 0))
    trash = await db.fetchone("SELECT COUNT(*) AS n FROM subtitle_trash WHERE restored_at IS NULL AND purged_at IS NULL")
    return {"titles": titles, "ready": ready_total, "waiting": waiting_total, "in_trash": trash["n"],
            "trash_days": await db.get_setting("subtitle_trash_days")}


async def purge_trash() -> int:
    days = int(await db.get_setting("subtitle_trash_days") or 30)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = await db.fetchall("SELECT * FROM subtitle_trash WHERE restored_at IS NULL AND purged_at IS NULL AND removed_at < ?", (cutoff,))
    for r in rows:
        Path(r["trash_path"]).unlink(missing_ok=True)
        try:
            Path(r["trash_path"]).parent.rmdir()
        except OSError:
            pass
        await db.execute("UPDATE subtitle_trash SET purged_at=? WHERE id=?", (_now(), r["id"]))
    return len(rows)


async def remove_all(job: jobs.Job, roles: set[str] | None = None) -> str:
    """Every title: remove the files that are ready (only those roles, if given). Empties the trash of
    files older than the set number of days."""
    ov = await overview()
    todo = [t for t in ov["titles"] if any(f["ready"] and (roles is None or f["role"] in roles) for f in t["files"])]
    await job.set_total(len(todo))
    removed = 0
    for t in todo:
        await job.checkpoint()
        c = await candidates(t["id"])
        ready = [e for e in c["external"] if e["ready"] and (roles is None or e["role"] in roles)]
        for e in ready:
            sub = await db.fetchone("SELECT * FROM subtitle WHERE id=?", (e["subtitle_id"],))
            if not sub:
                continue
            try:
                msg = await _remove_one(job, t["id"], sub, e)
                removed += 1
                await job.log("subtitles", msg, level="success", item_id=t["id"])
            except Exception as ex:  # noqa: BLE001
                await job.log("subtitles", f"Could not remove {sub['ref']}: {ex}", level="error", item_id=t["id"])
        await _plex_refresh(t["id"])
        await _bazarr_wants_back(job, t["id"], ready)
        events.item_changed(t["id"])
        await job.advance(message=t["title"])
    purged = await purge_trash()
    return f"Removed {removed} subtitle file{'s' if removed != 1 else ''} from {len(todo)} title{'s' if len(todo) != 1 else ''}" + \
        (f"; emptied {purged} from the trash" if purged else "")

