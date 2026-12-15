"""Damaged files: find them from what Muxarr reports, and replace them through Radarr/Sonarr.

Finding: Muxarr runs mkvmerge/ffmpeg over the whole file. When it says the source looks damaged,
couldn't read part of it, or the output came out shorter than the file should be, the file is
broken (its other errors, like a profile problem, are not about the file and stay under Muxarr).

Replacing, one title at a time:
1. Radarr/Sonarr search the indexers (interactive search) for the movie or episode.
2. The release the damaged file came from is skipped (it would likely be broken the same way),
   and so is anything the profile turns down for a reason other than "the file on disk is as good".
3. Only when a replacement is there is the damaged file deleted in Radarr/Sonarr (they won't
   import a file of the same quality over an existing one), and the best release is grabbed.
   Radarr/Sonarr's recycle bin, if set, keeps the deleted file.
4. When Radarr/Sonarr import the new file (their webhook), the entry is marked replaced.
If nothing suitable is found, the file is left untouched and stays on the list for you to find a
copy yourself.
"""
import asyncio
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

from . import db, events, jobs

SCHEMA = """
CREATE TABLE IF NOT EXISTS damaged_file (
    file_name   TEXT PRIMARY KEY,
    item_id     INTEGER,
    status      TEXT NOT NULL DEFAULT 'damaged',   -- damaged | grabbed | no_release | failed | replaced | dismissed
    release     TEXT,
    note        TEXT,
    updated_at  TEXT
);
"""
EXTRA_COLUMNS = (("subs", "TEXT"), ("old_path", "TEXT"))   # subtitle files kept aside while replacing


async def migrate(conn):
    async with conn.execute("PRAGMA table_info(damaged_file)") as cur:
        cols = {r[1] for r in await cur.fetchall()}
    for col, decl in EXTRA_COLUMNS:
        if col not in cols:
            await conn.execute(f"ALTER TABLE damaged_file ADD COLUMN {col} {decl}")

DAMAGED = re.compile(r"looks damaged|could not read part|may be truncated|truncated|shorter than the expected|"
                     r"corrupt|invalid data found|error while decoding|EBML|unexpected end of file", re.I)
# Rejections that only say the file on disk is already as good: fine for a replacement.
OK_REJECTION = re.compile(r"existing file|not an upgrade|cutoff|equal or higher preference|delay profile|already (have|exists)", re.I)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def is_damage(error: str | None) -> bool:
    return bool(error and DAMAGED.search(error))


async def _set(file_name: str, item_id, status: str, release=None, note=None):
    await db.execute(
        "INSERT INTO damaged_file (file_name, item_id, status, release, note, updated_at) VALUES (?,?,?,?,?,?) "
        "ON CONFLICT(file_name) DO UPDATE SET item_id=coalesce(excluded.item_id, item_id), status=excluded.status, "
        "release=excluded.release, note=excluded.note, updated_at=excluded.updated_at",
        (file_name, item_id, status, release, note, _now()))


async def overview() -> dict:
    """Damaged files from Muxarr's latest results, with where each one stands."""
    from . import muxarr
    state = {r["file_name"]: r for r in await db.fetchall("SELECT * FROM damaged_file")}
    rows = []
    seen = set()
    for f in await muxarr.failures(2000):
        name = f.get("file_name")
        if not name or not is_damage(f.get("error")):
            continue
        seen.add(name)
        st = state.get(name) or {}
        if st.get("status") == "dismissed":
            continue
        rows.append(_row(name, f.get("item"), f.get("error"), f.get("file_path"), st, f.get("real_name")))
    # Ones being replaced, or replaced lately, whose Muxarr failure is no longer the latest result.
    for name, st in state.items():
        if name in seen or st["status"] in ("dismissed", "damaged"):
            continue
        item = await db.fetchone("SELECT i.id, i.title, i.year, i.kind, i.season, i.episode, p.title AS show_title "
                                 "FROM item i LEFT JOIN item p ON p.id=i.parent_id WHERE i.id=?", (st["item_id"],)) if st["item_id"] else None
        rows.append(_row(name, item, None, None, st))
    order = {"damaged": 0, "failed": 1, "no_release": 2, "grabbed": 3, "replaced": 4}
    rows.sort(key=lambda r: (order.get(r["status"], 9), r["name"]))
    counts = {k: sum(1 for r in rows if r["status"] == k) for k in order}
    return {"items": rows, "counts": counts}


def _row(name, item, error, path, st, real=None) -> dict:
    from .subproblems import _title
    return {"file_name": name, "real_name": real or name, "item_id": (item or {}).get("id") or st.get("item_id"),
            "poster_id": (item or {}).get("id"), "name": _title(item) if item else name, "path": path,
            "error": error, "status": st.get("status") or "damaged", "release": st.get("release"),
            "note": st.get("note"), "updated_at": st.get("updated_at")}


async def _current_file(item, show, conn, client) -> tuple[int | None, str | None, int | None]:
    """(file id in Radarr/Sonarr, the release name it came from, the episode id)."""
    if conn["kind"] == "radarr":
        m = await client.movie(show["arr_id"])
        f = (m or {}).get("movieFile") or {}
        return f.get("id"), f.get("sceneName") or f.get("releaseGroup"), None
    episodes = await client.episodes(show["arr_id"]) or []
    ep = next((e for e in episodes if e.get("seasonNumber") == item["season"] and e.get("episodeNumber") == item["episode"]), None)
    if not ep:
        raise LookupError("Sonarr doesn't have this episode")
    files = {f["id"]: f for f in await client.episode_files(show["arr_id"]) or []}
    f = files.get(ep.get("episodeFileId")) or {}
    return f.get("id"), f.get("sceneName"), ep["id"]


def pick(releases: list[dict], old_release: str | None) -> dict | None:
    """The best release Radarr/Sonarr would take if the damaged file weren't there."""
    def usable(r):
        if r.get("downloadAllowed") is False:
            return False
        if old_release and (r.get("title") or "").lower() == old_release.lower():
            return False
        rej = [x if isinstance(x, str) else (x or {}).get("reason", "") for x in r.get("rejections") or []]
        return r.get("approved") or all(OK_REJECTION.search(x or "") for x in rej)
    ok = [r for r in releases or [] if usable(r)]
    ok.sort(key=lambda r: (r.get("qualityWeight") or 0, r.get("customFormatScore") or 0, r.get("seeders") or 0), reverse=True)
    return ok[0] if ok else None


def _backup_dir(item_id: int):
    from .subfix import _config
    return _config() / "backup" / "replaced" / str(item_id)


async def _keep_subs(file_name: str, item_id: int) -> int:
    """Copy the title's subtitle files aside before Radarr/Sonarr delete the video: they delete the
    subtitle files next to it too. They are put back when the replacement has been imported."""
    from .scanner import find_sidecars
    row = await db.fetchone("SELECT local_path FROM media_file WHERE item_id=? AND local_path IS NOT NULL ORDER BY id DESC LIMIT 1", (item_id,))
    if not row or not Path(row["local_path"]).parent.exists():
        return 0
    video = Path(row["local_path"])
    dest = _backup_dir(item_id)
    dest.mkdir(parents=True, exist_ok=True)
    kept = []
    for sc in find_sidecars(str(video)):
        src = video.parent / sc["file"]
        try:
            shutil.copy2(src, dest / sc["file"])
            kept.append({"suffix": sc["file"][len(video.stem):], "copy": str(dest / sc["file"])})
        except OSError:
            continue
    st = video.stat() if video.exists() else None
    old = {"path": str(video), "size": st.st_size if st else None, "mtime": st.st_mtime if st else None}
    await db.execute("UPDATE damaged_file SET subs=?, old_path=? WHERE file_name=?", (json.dumps(kept), json.dumps(old), file_name))
    return len(kept)


async def _put_back_subs(file_name: str, item_id: int, wait: bool = True) -> str | None:
    """After the import: copy the kept subtitle files next to the new video, named after it.
    A subtitle Bazarr already fetched for the new file is kept; the old one stays as a copy."""
    from . import library
    st = await db.fetchone("SELECT subs, old_path FROM damaged_file WHERE file_name=?", (file_name,))
    subs = json.loads((st or {}).get("subs") or "[]")
    if not subs:
        return None
    old = json.loads(st["old_path"]) if (st.get("old_path") or "").startswith("{") else {"path": st.get("old_path")}

    def is_new(p: Path) -> bool:
        """A different file than the damaged one: another name, or the same name with other contents."""
        if not old.get("path") or str(p) != old["path"]:
            return True
        try:
            now = p.stat()
        except OSError:
            return False
        return (now.st_size, now.st_mtime) != (old.get("size"), old.get("mtime"))
    video = None
    for _ in range(20 if wait else 1):          # up to 10 minutes for Plex and Curatarr to see the new file
        item = await db.fetchone("SELECT plex_key, parent_id FROM item WHERE id=?", (item_id,))
        if item and item["plex_key"]:
            try:
                await library.refresh_plex_item(item["plex_key"])
            except Exception:  # noqa: BLE001
                pass
        row = await db.fetchone("SELECT local_path FROM media_file WHERE item_id=? AND local_path IS NOT NULL ORDER BY id DESC LIMIT 1", (item_id,))
        if row and Path(row["local_path"]).exists() and is_new(Path(row["local_path"])):
            video = Path(row["local_path"])
            break
        if wait:
            await asyncio.sleep(30)
    if not video:
        return "the new file isn't in the library yet; the subtitles are kept in /config/backup/replaced"
    back, skipped = 0, 0
    for s in subs:
        target = video.parent / f"{video.stem}{s['suffix']}"
        if target.exists():
            skipped += 1
            continue
        try:
            shutil.copy2(s["copy"], target)
            back += 1
        except OSError:
            skipped += 1
    await db.execute("UPDATE damaged_file SET subs=NULL WHERE file_name=?", (file_name,))
    from . import jobs as _jobs, subtitles
    await _jobs.start("subtitles", "Analyse subtitles", lambda job: subtitles.analyse(job, item_id=item_id), item_id=item_id, exclusive=False)
    msg = (f"put back {back} subtitle file{'s' if back != 1 else ''} next to the new file"
           + (f" ({skipped} already had a new one from Bazarr; the old ones are in /config/backup/replaced)" if skipped else "")
           + ". They were timed for the old file, so Clean & sync checks their timing")
    await events.log("curatarr", f"{video.name}: {msg}", level="success", item_id=item_id)
    return msg


async def replace_one(file_name: str, item_id: int, job=None) -> str:
    from . import locks
    from .replace import _context
    if await locks.is_locked(item_id):
        await _set(file_name, item_id, "failed", None, "Locked as final: unlock it to replace the file")
        return "failed"
    try:
        item, show, conn, client = await _context(item_id)
        arr = conn["kind"].capitalize()
        file_id, old_release, episode_id = await _current_file(item, show, conn, client)
        label = show["title"] if item["kind"] == "movie" else f"{show['title']} S{item['season']:02d}E{item['episode']:02d}"
        if job:
            await job.message(f"{label}: {arr} searches")
        if conn["kind"] == "radarr":
            releases = await client.releases(show["arr_id"], item_id=item_id, describe=f"Radarr: search a replacement for “{label}”")
        else:
            releases = await client.releases(episode_id=episode_id, item_id=item_id, describe=f"Sonarr: search a replacement for {label}")
        best = pick(releases, old_release)
        pack = False
        if not best and conn["kind"] == "sonarr" and not await locks.locked_episodes(show["id"], item["season"]):
            # Nothing for the episode alone: a season pack has it too. Sonarr imports the damaged (by
            # then missing) episode from it; the other episodes only if the pack is an upgrade.
            if job:
                await job.message(f"{label}: nothing for the episode, Sonarr searches for season packs")
            season_rel = await client.releases(series_id=show["arr_id"], season=item["season"], item_id=item_id,
                                               describe=f"Sonarr: search season {item['season']} packs for {label}")
            best = pick([r for r in season_rel or [] if r.get("fullSeason")], old_release)
            pack = bool(best)
            releases = (releases or []) + (season_rel or [])
        if not best:
            note = (f"{arr} found {len(releases or [])} releases, none it would take"
                    + (" apart from the one the damaged file came from" if old_release else "") + "; find a copy yourself")
            await _set(file_name, item_id, "no_release", None, note)
            await events.log(conn["kind"], f"{label}: no replacement found – the damaged file is left as it is", level="warning", item_id=item_id)
            return "no_release"
        kept = await _keep_subs(file_name, item_id)
        if kept:
            await events.log("curatarr", f"{label}: kept {kept} subtitle file{'s' if kept != 1 else ''} aside; "
                             f"{arr} deletes them with the video, Curatarr puts them back after the import", item_id=item_id)
        if file_id:
            await client.delete_file(file_id, item_id=item_id, describe=f"{arr}: delete the damaged file of “{label}”")
        await client.grab(best["guid"], best["indexerId"], item_id=item_id,
                          describe=f"{arr}: grab “{best.get('title')}” to replace the damaged file")
        await _set(file_name, item_id, "grabbed", best.get("title"),
                   f"{'season pack, ' if pack else ''}{((best.get('quality') or {}).get('quality') or {}).get('name') or ''}, "
                   f"score {best.get('customFormatScore')}")
        await events.log(conn["kind"], f"{label}: damaged file deleted, {arr} is downloading “{best.get('title')}”",
                         level="success", item_id=item_id)
        return "grabbed"
    except Exception as e:  # noqa: BLE001
        await _set(file_name, item_id, "failed", None, str(e)[:300])
        await events.log("curatarr", f"Replacing {file_name} failed: {e}", level="error", item_id=item_id)
        return "failed"


async def replace_all(job: jobs.Job, names: list[str] | None = None) -> str:
    rows = [r for r in (await overview())["items"]
            if r["status"] in ("damaged", "failed", "no_release") and r["item_id"] and (names is None or r["file_name"] in names)]
    await job.set_total(len(rows))
    out: dict[str, int] = {}
    for r in rows:
        await job.checkpoint()
        res = await replace_one(r["file_name"], r["item_id"], job)
        out[res] = out.get(res, 0) + 1
        events.item_changed(r["item_id"])
        await job.advance(message=r["name"])
    return (f"Damaged files: {out.get('grabbed', 0)} replacements downloading, {out.get('no_release', 0)} with nothing found"
            + (f", {out['failed']} failed" if out.get("failed") else ""))


async def imported(item_ids: list[int]) -> None:
    """Radarr/Sonarr imported a file for these titles: a replacement in progress is done."""
    for i in item_ids:
        rows = await db.fetchall("SELECT file_name FROM damaged_file WHERE item_id=? AND status='grabbed'", (i,))
        for r in rows:
            await _set(r["file_name"], i, "replaced", None, "Imported by Radarr/Sonarr")
            await events.log("curatarr", f"Damaged file replaced: {Path(r['file_name']).name}", level="success", item_id=i)
            asyncio.create_task(_put_back_later(r["file_name"], i))


async def _put_back_later(file_name: str, item_id: int):
    try:
        res = await _put_back_subs(file_name, item_id)
        if res:
            await db.execute("UPDATE damaged_file SET note=? WHERE file_name=?", (f"Imported; {res}", file_name))
    except Exception as e:  # noqa: BLE001
        await events.log("curatarr", f"Putting the subtitles back failed: {e}; they are in /config/backup/replaced",
                         level="warning", item_id=item_id)


async def put_back_pending() -> int:
    """After a restart: replaced files whose subtitles weren't put back yet."""
    n = 0
    for r in await db.fetchall("SELECT file_name, item_id FROM damaged_file WHERE status='replaced' AND subs IS NOT NULL"):
        if await _put_back_subs(r["file_name"], r["item_id"], wait=False):
            n += 1
    return n


async def check_grabbed() -> int:
    """For replacements whose import notification may have been missed (Curatarr was restarting):
    ask Radarr/Sonarr whether the title has a file again."""
    from .replace import _context
    done = 0
    for r in await db.fetchall("SELECT * FROM damaged_file WHERE status='grabbed' AND item_id IS NOT NULL"):
        try:
            item, show, conn, client = await _context(r["item_id"])
            file_id, _, _ = await _current_file(item, show, conn, client)
        except Exception:  # noqa: BLE001 - not reachable now: try again next time
            continue
        if file_id:
            await imported([r["item_id"]])
            done += 1
    return done


async def dismiss(file_name: str, undo: bool = False) -> dict:
    await _set(file_name, None, "damaged" if undo else "dismissed")
    return {"ok": True}
