"""Rewrite a video file once: as MKV, and without the subtitle tracks approved files have replaced.

A track goes only when its language has an approved external subtitle that stays; when every wanted
language has one, the tracks in other languages go too (the end state: no subtitles inside the video).
The text of the tracks is copied out and kept (see versions) before the file is written. Tracks that
are pictures (PGS, VobSub) can't be kept as text. Muxarr can neither drop particular tracks of one
file nor change the container, so Curatarr does this one step itself with mkvmerge (MKVToolNix): a
remux, no re-encoding, every other track and all chapters and attachments kept.

Before the original is replaced:
- the file must not be hard-linked (a torrent client still sharing it), and there must be room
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
    everything = bool(wanted) and all(l in replaced for l in wanted)
    out = []
    files = {}
    for r in rows:
        if r["kind"] == "embedded" and (r["language"] in replaced or everything):
            files.setdefault(r["media_file_id"], []).append(r)
    for file_id, tracks in files.items():
        f = await db.fetchone("SELECT * FROM media_file WHERE id=?", (file_id,))
        local = await _local(f)
        entry = {"media_file_id": file_id, "file": local.name if local else f["plex_path"].rsplit("/", 1)[-1],
                 "size": f.get("size"),
                 "tracks": [{"subtitle_id": t["id"], "ref": t["ref"], "language": t["language"], "title": t.get("title"),
                             "forced": bool(t["forced"]), "sdh": bool(t["sdh"]), "format": t.get("format"),
                             "replaced_by": replaced.get(t["language"]) or "not needed"} for t in sorted(tracks, key=lambda x: int(x["ref"]))]}
        why = None
        if not local or not local.exists():
            why = "The video file is not reachable inside the container"
        elif any(t["status"] == "embedded" for t in tracks):
            why = "The text of the tracks has to be copied out and kept first"
        else:
            why = blocked(local)
        entry["ready"], entry["why_not"] = why is None, why
        out.append(entry)
    return out


def blocked(local: Path) -> str | None:
    """Why the file can't be rewritten now, or None."""
    st = local.stat()
    if st.st_nlink > 1:
        return "Hard-linked: a torrent client still shares this file"
    if shutil.disk_usage(local.parent).free < st.st_size * 1.05 + 200_000_000:
        return "Not enough free space for a copy next to it"
    if local.suffix.lower() != ".mkv" and local.with_suffix(".mkv").exists():
        return f"{local.with_suffix('.mkv').name} already exists next to it"
    return None


async def _dolby_vision(path: Path) -> bool:
    code, out = await _run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_streams", "-of", "json", str(path)], timeout=120)
    return code == 0 and "DOVI configuration" in out


async def _video_end(path: Path) -> float | None:
    """When the last picture is shown, read from the end of the file: the same however the file is packed."""
    code, out = await _run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)], timeout=300)
    try:
        start = max(0, int(float(out.strip())) - 60)
    except ValueError:
        return None
    code, out = await _run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time", "-read_intervals", f"{start}%",
                            "-of", "csv=p=0", str(path)], timeout=300)
    times = [float(x.strip(",")) for x in out.split() if x.strip(",").replace(".", "", 1).isdigit()]
    return max(times) if code == 0 and times else None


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


def _kind(codec: str | None) -> str:
    return (codec or "").split("/")[0].strip().upper()


def _summary(info: dict) -> dict:
    tracks = info.get("tracks") or []
    by_type = {t: [x for x in tracks if x["type"] == t] for t in ("video", "audio", "subtitles")}
    return {"video": [(x["codec"]) for x in by_type["video"]],
            "audio": [(x["codec"], (x.get("properties") or {}).get("language")) for x in by_type["audio"]],
            "subtitles": by_type["subtitles"], "video_kinds": [_kind(x["codec"]) for x in by_type["video"]],
            "audio_kinds": [_kind(x["codec"]) for x in by_type["audio"]],
            "duration": int(((info.get("container") or {}).get("properties") or {}).get("duration") or 0),
            "chapters": len(info.get("chapters") or []), "attachments": len(info.get("attachments") or [])}


async def strip_file(job: jobs.Job, item_id: int, entry: dict) -> str:
    """Remux one file to MKV without the given subtitle tracks (none is fine for a file that isn't MKV yet),
    check the result, and put it in place."""
    from . import subtitles, versions
    from .subtitles import _lowest_priority
    global _lock
    if _lock is None:
        _lock = asyncio.Lock()
    f = await db.fetchone("SELECT * FROM media_file WHERE id=?", (entry["media_file_id"],))
    src = await _local(f)
    dst = src.with_suffix(".mkv") if src.suffix.lower() != ".mkv" else src
    await versions.keep_all(item_id)
    async with _lock:
        before_stat = src.stat()
        if dst != src and dst.exists():
            raise RuntimeError(f"{dst.name} already exists next to it")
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
        what = ([f"without {len(drop_ids)} subtitle track{'s' if len(drop_ids) != 1 else ''}"] if drop_ids else []) + (["as MKV"] if dst != src else [])
        await job.message(f"{src.name}: writing a copy {' '.join(what)}")
        sel = [] if not drop_ids else ["--no-subtitles"] if not keep_subs else ["--subtitle-tracks", "!" + ",".join(drop_ids)]
        code, out = await _run(_lowest_priority(["mkvmerge", "-q", "-o", str(tmp), *sel, str(src)]))
        try:
            if code not in (0, 1) or not tmp.exists():          # 1 = finished with warnings
                raise RuntimeError(f"mkvmerge failed: {out[-300:]}")
            new = _summary(await _identify(tmp))
            problems = []
            # From MP4 the same track can be named a little differently, so there its kind is compared.
            v, a = ("video", "audio") if dst == src else ("video_kinds", "audio_kinds")
            if new[v] != info[v]:
                problems.append("video tracks differ")
            if new[a] != info[a]:
                problems.append("audio tracks differ")
            if dst != src and await _dolby_vision(src) and not await _dolby_vision(tmp):
                problems.append("Dolby Vision would be lost")
            if [s.get("codec") for s in new["subtitles"]] != [s.get("codec") for s in keep_subs]:
                problems.append("the remaining subtitle tracks differ")
            if dst != src or abs(new["duration"] - info["duration"]) > 1_000_000_000:
                # MP4 gives no length here, and a subtitle can run on after the film: ask where the pictures end.
                was, now_ends = await _video_end(src), await _video_end(tmp)
                if was is None or now_ends is None or abs(was - now_ends) > 0.5:
                    problems.append(f"the video ends at another time ({was} s, and {now_ends} s in the copy)")
            if new["chapters"] != info["chapters"] or (dst == src and new["attachments"] != info["attachments"]):
                problems.append("chapters or attachments differ")
            size_after = tmp.stat().st_size
            # What the removed tracks can account for, plus a little for the packing itself.
            pics = sum(1 for d in dropped if not (d["codec"] or "").startswith(("SubRip", "SubStation", "Timed", "tx3g", "S_TEXT")))
            room = before_stat.st_size * 0.02 + 5_000_000 + 3_000_000 * (len(dropped) - pics) + 120_000_000 * pics
            if size_after < before_stat.st_size - room:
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
            os.replace(tmp, dst)
            if dst != src:
                src.unlink()
        finally:
            tmp.unlink(missing_ok=True)

    await db.execute("INSERT INTO embedded_strip (item_id, media_file_id, file, removed, size_before, size_after, at) VALUES (?,?,?,?,?,?,?)",
                     (item_id, f["id"], src.name, json.dumps(dropped), before_stat.st_size, size_after,
                      datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")))
    # Read the file again, so Curatarr and Plex no longer list the tracks.
    from . import fixes, scanner
    mappings = await db.get_setting("path_mappings")
    f = await db.fetchone("SELECT * FROM media_file WHERE id=?", (f["id"],))
    if dst != src:
        await _renamed(item_id, f, src, dst, job)
        f = await db.fetchone("SELECT * FROM media_file WHERE id=?", (f["id"],))
    await scanner.probe_file(f, mappings, force=True, job_id=job.id)
    await db.commit()
    old_duration = f.get("duration")
    f = await db.fetchone("SELECT * FROM media_file WHERE id=?", (f["id"],))
    await versions.restamp(item_id, old_duration, f.get("duration"))
    await subtitles.inventory_file(f, mappings, force=True, job_id=job.id)
    await db.commit()
    await fixes.tell_plex({item_id}, job.id)
    events.item_changed(item_id)
    langs = ", ".join(f"{(d['language'] or '?').upper()} (track {d['track']})" for d in dropped)
    return "; ".join(([f"{dst.name}: repacked from {src.suffix[1:].upper()} to MKV"] if dst != src else []) +
                     ([f"{dst.name}: removed embedded {langs}; the approved external files stay"] if dropped else []))


async def _renamed(item_id: int, f: dict, src: Path, dst: Path, job):
    """The file has a new name: Curatarr's own records, then Radarr/Sonarr and Plex."""
    plex_path = f["plex_path"][: -len(src.suffix)] + dst.suffix
    await db.execute("UPDATE media_file SET plex_path=?, local_path=? WHERE id=?", (plex_path, str(dst), f["id"]))
    await db.execute("UPDATE arr_item SET file_path=substr(file_path, 1, length(file_path)-?) || ? WHERE kind='movie' AND file_path LIKE ?",
                     (len(src.suffix), dst.suffix, "%/" + src.name))
    item = await db.fetchone("SELECT * FROM item WHERE id=?", (item_id,))
    top = item if item["kind"] == "movie" else await db.fetchone("SELECT * FROM item WHERE id=?", (item["parent_id"],))
    try:
        from .clients import client_for
        from . import library
        conns = await library.connections("radarr" if item["kind"] == "movie" else "sonarr")
        conn = next((c for c in conns if c["id"] == top.get("arr_conn_id")), conns[0] if conns else None)
        if conn and top.get("arr_id"):
            body = {"name": "RefreshMovie", "movieIds": [top["arr_id"]]} if item["kind"] == "movie" else {"name": "RefreshSeries", "seriesId": top["arr_id"]}
            await client_for(conn).request("POST", "/api/v3/command", json=body, log=True, item_id=item_id, job_id=job.id,
                                           describe=f"{conn['kind'].title()}: look at the files again ({dst.name} replaced {src.name})")
        plex = await library.plex_connection()
        if plex and top.get("plex_section"):
            await client_for(plex).request("GET", f"/library/sections/{top['plex_section']}/refresh", params={"path": plex_path.rsplit("/", 1)[0]},
                                           log=True, item_id=item_id, job_id=job.id, describe="Plex: scan the folder")
    except Exception as e:  # noqa: BLE001 - they notice on their own next scan
        await job.log("curatarr", f"{dst.name}: couldn't tell the other programs about the new name: {e}", level="warning", item_id=item_id)


async def rewrite(job, item_id: int) -> tuple[list[str], str | None]:
    """Everything this title's files need rewriting for, in one go per file. Returns (done, why something had to wait)."""
    todo = {e["media_file_id"]: e for e in await candidates(item_id)}
    for f in await db.fetchall("SELECT * FROM media_file WHERE item_id=?", (item_id,)):
        local = await _local(f)
        if f["id"] not in todo and local and local.exists() and local.suffix.lower() != ".mkv":
            why = blocked(local)
            unread = await db.fetchone("SELECT 1 FROM subtitle WHERE media_file_id=? AND kind='embedded' AND status='embedded'", (f["id"],))
            if unread:
                why = "The text of the tracks has to be copied out and kept first"
            todo[f["id"]] = {"media_file_id": f["id"], "file": local.name, "tracks": [], "ready": why is None, "why_not": why}
    done, waits = [], None
    for e in todo.values():
        if not e["ready"]:
            waits = e["why_not"]
            continue
        msg = await strip_file(job, item_id, e)
        done.append(msg)
        await job.log("subtitles", msg, level="success", item_id=item_id)
    return done, waits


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
