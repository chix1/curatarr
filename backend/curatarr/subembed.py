"""Remove embedded subtitle tracks from MKV files once an approved external subtitle replaces them.

A track goes only when its language has an approved external subtitle that stays (the end state:
subtitles live next to the video, checked and approved). Muxarr can't be told which tracks of one
file to drop, so Curatarr does this one step itself with mkvmerge (MKVToolNix): a remux, no
re-encoding, every other track and all chapters and attachments kept.

Before the original is replaced:
- the file must be MKV, not hard-linked (a torrent client still sharing it), and there must be room
  for a full copy next to it
- the tracks to drop are matched by position and their language is checked against mkvmerge's view
- the new file is read back: same video and audio tracks, the expected subtitle tracks, the same
  duration, a sensible size, and the original unchanged meanwhile
Then the new file takes the original's place in one step (same folder, same disk), with the same
permissions. It runs at the lowest CPU and disk priority, one file at a time.
"""
import asyncio
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

from . import db, events, jobs
from .paths import map_path

SCHEMA = """
CREATE TABLE IF NOT EXISTS embedded_strip (
    id            INTEGER PRIMARY KEY,
    item_id       INTEGER NOT NULL,
    media_file_id INTEGER NOT NULL,
    file          TEXT NOT NULL,
    removed       TEXT NOT NULL,             -- json list of the tracks taken out
    size_before   INTEGER,
    size_after    INTEGER,
    at            TEXT NOT NULL
);
"""

ISO3 = {"eng": "en", "swe": "sv", "dan": "da", "nor": "no", "nob": "nb", "nno": "nn", "fin": "fi", "ger": "de", "deu": "de",
        "fre": "fr", "fra": "fr", "spa": "es", "ita": "it", "dut": "nl", "nld": "nl", "por": "pt", "pol": "pl", "rus": "ru",
        "jpn": "ja", "chi": "zh", "zho": "zh", "kor": "ko", "ice": "is", "isl": "is", "und": None}

_lock: asyncio.Lock | None = None


def _two(code: str | None) -> str | None:
    if not code:
        return None
    code = code.lower().split("-")[0]
    return ISO3.get(code, code if len(code) == 2 else code[:2])


async def _local(f: dict) -> Path | None:
    p = f.get("local_path") or map_path(f["plex_path"], await db.get_setting("path_mappings"))
    return Path(p) if p else None


async def candidates(item_id: int) -> list[dict]:
    """Per video file: the embedded tracks that can go, and whether the file can be rewritten now."""
    from . import subfix
    rows = await subfix._subs_of(item_id)
    wanted = await db.get_setting("subtitle_languages") or ["sv", "en"]
    p = subfix.plan(rows, wanted)
    by_id = {r["id"]: r for r in rows}
    replaced = {}
    for lang, slot in p["slots"].items():
        w = by_id.get(slot.get("winner"))
        if w and w["kind"] == "external" and w.get("approved_at") and w["status"] == "ok":
            replaced[lang] = w["ref"]
    out = []
    files = {}
    for r in rows:
        if r["kind"] == "embedded" and r["language"] in replaced:
            files.setdefault(r["media_file_id"], []).append(r)
    for file_id, tracks in files.items():
        f = await db.fetchone("SELECT * FROM media_file WHERE id=?", (file_id,))
        local = await _local(f)
        entry = {"media_file_id": file_id, "file": local.name if local else f["plex_path"].rsplit("/", 1)[-1],
                 "size": f.get("size"),
                 "tracks": [{"subtitle_id": t["id"], "ref": t["ref"], "language": t["language"], "title": t.get("title"),
                             "forced": bool(t["forced"]), "sdh": bool(t["sdh"]), "format": t.get("format"),
                             "replaced_by": replaced[t["language"]]} for t in sorted(tracks, key=lambda x: int(x["ref"]))]}
        why = None
        if not local or not local.exists():
            why = "The video file is not reachable inside the container"
        elif local.suffix.lower() != ".mkv":
            why = f"Only MKV files ({local.suffix} isn't)"
        else:
            st = local.stat()
            if st.st_nlink > 1:
                why = "Hard-linked: a torrent client still shares this file"
            elif shutil.disk_usage(local.parent).free < st.st_size * 1.05 + 200_000_000:
                why = "Not enough free space for a copy next to it"
        entry["ready"], entry["why_not"] = why is None, why
        out.append(entry)
    return out


async def _run(args: list[str], timeout: int = 7200) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return 124, "timed out"
    return proc.returncode, (out or b"").decode(errors="replace")


async def _identify(path: Path) -> dict:
    code, out = await _run(["mkvmerge", "-J", str(path)], timeout=300)
    if code != 0:
        raise RuntimeError(f"mkvmerge could not read {path.name}: {out[-300:]}")
    return json.loads(out)


def _summary(info: dict) -> dict:
    tracks = info.get("tracks") or []
    by_type = {t: [x for x in tracks if x["type"] == t] for t in ("video", "audio", "subtitles")}
    return {"video": [(x["codec"]) for x in by_type["video"]],
            "audio": [(x["codec"], (x.get("properties") or {}).get("language")) for x in by_type["audio"]],
            "subtitles": by_type["subtitles"],
            "duration": int(((info.get("container") or {}).get("properties") or {}).get("duration") or 0),
            "chapters": len(info.get("chapters") or []), "attachments": len(info.get("attachments") or [])}


async def strip_file(job: jobs.Job, item_id: int, entry: dict) -> str:
    """Remux one file without the given subtitle tracks, check the result, and put it in place."""
    from . import subtitles
    from .subtitles import _lowest_priority
    global _lock
    if _lock is None:
        _lock = asyncio.Lock()
    f = await db.fetchone("SELECT * FROM media_file WHERE id=?", (entry["media_file_id"],))
    src = await _local(f)
    async with _lock:
        before_stat = src.stat()
        if before_stat.st_nlink > 1:
            raise RuntimeError("Hard-linked: a torrent client still shares this file")
        info = _summary(await _identify(src))
        subs = info["subtitles"]
        drop_ids, dropped = [], []
        for t in entry["tracks"]:
            i = int(t["ref"])
            if i >= len(subs):
                raise RuntimeError(f"Subtitle track {i + 1} isn't in the file any more; read the file again first")
            mk = subs[i]
            lang = _two((mk.get("properties") or {}).get("language_ietf") or (mk.get("properties") or {}).get("language"))
            if lang and t["language"] and lang != t["language"]:
                raise RuntimeError(f"Track {i + 1} is {lang} in the file but {t['language']} in Curatarr; read the file again first")
            drop_ids.append(str(mk["id"]))
            dropped.append({"track": i + 1, "language": t["language"], "codec": mk.get("codec"),
                            "name": (mk.get("properties") or {}).get("track_name"), "replaced_by": t["replaced_by"]})
        keep_subs = [s for i, s in enumerate(subs) if str(s["id"]) not in drop_ids]

        tmp = src.with_name(f".{src.stem}.curatarr-tmp.mkv")
        tmp.unlink(missing_ok=True)
        await job.message(f"{src.name}: writing a copy without {len(drop_ids)} subtitle track{'s' if len(drop_ids) != 1 else ''}")
        code, out = await _run(_lowest_priority(["mkvmerge", "-q", "-o", str(tmp), "--subtitle-tracks", "!" + ",".join(drop_ids), str(src)]))
        try:
            if code not in (0, 1) or not tmp.exists():          # 1 = finished with warnings
                raise RuntimeError(f"mkvmerge failed: {out[-300:]}")
            new = _summary(await _identify(tmp))
            problems = []
            if new["video"] != info["video"]:
                problems.append("video tracks differ")
            if new["audio"] != info["audio"]:
                problems.append("audio tracks differ")
            if [s.get("codec") for s in new["subtitles"]] != [s.get("codec") for s in keep_subs]:
                problems.append("the remaining subtitle tracks differ")
            if abs(new["duration"] - info["duration"]) > 1_000_000_000:
                problems.append("the duration changed")
            if new["chapters"] != info["chapters"] or new["attachments"] != info["attachments"]:
                problems.append("chapters or attachments differ")
            size_after = tmp.stat().st_size
            if size_after < before_stat.st_size * 0.9:
                problems.append("the new file is much smaller")
            now = src.stat()
            if (now.st_size, now.st_mtime) != (before_stat.st_size, before_stat.st_mtime) or now.st_nlink > 1:
                problems.append("the original changed while the copy was written")
            if problems:
                raise RuntimeError("Not replaced: " + ", ".join(problems))
            os.chmod(tmp, before_stat.st_mode & 0o7777)
            try:
                os.chown(tmp, before_stat.st_uid, before_stat.st_gid)
            except OSError:
                pass
            os.replace(tmp, src)
        finally:
            tmp.unlink(missing_ok=True)

    await db.execute("INSERT INTO embedded_strip (item_id, media_file_id, file, removed, size_before, size_after, at) VALUES (?,?,?,?,?,?,?)",
                     (item_id, f["id"], src.name, json.dumps(dropped), before_stat.st_size, size_after,
                      datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")))
    # Read the file again, so Curatarr and Plex no longer list the tracks.
    from . import fixes, scanner
    mappings = await db.get_setting("path_mappings")
    f = await db.fetchone("SELECT * FROM media_file WHERE id=?", (f["id"],))
    await scanner.probe_file(f, mappings, force=True, job_id=job.id)
    await db.commit()
    f = await db.fetchone("SELECT * FROM media_file WHERE id=?", (f["id"],))
    await subtitles.inventory_file(f, mappings, force=True, job_id=job.id)
    await db.commit()
    await fixes.tell_plex({item_id}, job.id)
    events.item_changed(item_id)
    langs = ", ".join(f"{d['language'].upper()} (track {d['track']})" for d in dropped)
    return f"{src.name}: removed embedded {langs}; the approved external files stay"


async def strip(job: jobs.Job, item_id: int) -> str:
    todo = [e for e in await candidates(item_id) if e["ready"]]
    await job.set_total(len(todo))
    done = []
    for e in todo:
        await job.checkpoint()
        try:
            msg = await strip_file(job, item_id, e)
            done.append(msg)
            await job.log("subtitles", msg, level="success", item_id=item_id)
        except Exception as ex:  # noqa: BLE001
            await job.log("subtitles", f"{e['file']}: {ex}", level="error", item_id=item_id)
        await job.advance(message=e["file"])
    return f"Removed embedded subtitles from {len(done)} of {len(todo)} file{'s' if len(todo) != 1 else ''}"


async def overview() -> dict:
    rows = await db.fetchall("SELECT DISTINCT s.item_id FROM subtitle s WHERE s.kind='embedded' AND EXISTS "
                             "(SELECT 1 FROM subtitle e WHERE e.item_id=s.item_id AND e.kind='external' AND e.approved_at IS NOT NULL)")
    titles, ready = [], 0
    for r in rows:
        c = await candidates(r["item_id"])
        if not c:
            continue
        item = await db.fetchone("SELECT i.id, i.title, i.year, i.kind, i.season, i.episode, p.title AS show_title "
                                 "FROM item i LEFT JOIN item p ON p.id=i.parent_id WHERE i.id=?", (r["item_id"],))
        if not item:
            continue
        n = sum(1 for e in c if e["ready"])
        ready += n
        titles.append({**item, "files": c, "ready": n})
    done = await db.fetchone("SELECT count(*) AS n FROM embedded_strip")
    return {"titles": titles, "ready_files": ready, "done": done["n"]}


async def strip_all(job: jobs.Job) -> str:
    ov = await overview()
    todo = [(t["id"], e) for t in ov["titles"] for e in t["files"] if e["ready"]]
    await job.set_total(len(todo))
    ok = 0
    for item_id, e in todo:
        await job.checkpoint()
        try:
            await job.log("subtitles", await strip_file(job, item_id, e), level="success", item_id=item_id)
            ok += 1
        except Exception as ex:  # noqa: BLE001
            await job.log("subtitles", f"{e['file']}: {ex}", level="error", item_id=item_id)
        await job.advance(message=e["file"])
    return f"Removed embedded subtitles from {ok} of {len(todo)} file{'s' if len(todo) != 1 else ''}"


async def history(item_id: int) -> list[dict]:
    rows = await db.fetchall("SELECT * FROM embedded_strip WHERE item_id=? ORDER BY id DESC", (item_id,))
    return [{**r, "removed": json.loads(r["removed"])} for r in rows]
