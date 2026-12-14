"""Track information straight from Plex.

Plex has already analysed every file (codec, bit depth, colour, Dolby Vision, audio and
subtitle tracks with languages, external subtitles). Reading it through the API takes
minutes for a whole library, 50 titles per request, and never touches the disks.
ffprobe is only used for files Plex hasn't analysed and to verify a file after a change.
"""
import asyncio
import json

from . import db, events, jobs, languages, library, scanner
from .clients import ServiceError, client_for
from .paths import map_path

BATCH = 50
PARALLEL = 4


def _bool(v):
    return v in (True, 1, "1", "true")


def _video(s: dict) -> dict:
    display = " ".join(x for x in (s.get("displayTitle"), s.get("extendedDisplayTitle")) if x)
    return {
        "codec": s.get("codec"), "profile": s.get("profile"), "width": s.get("width"), "height": s.get("height"),
        "bits": int(s["bitDepth"]) if s.get("bitDepth") else None, "fps": s.get("frameRate"),
        "bitrate": int(s["bitrate"]) * 1000 if s.get("bitrate") else None,
        # Keys are always present: a missing value means "not set in the file", not "not read".
        "color_primaries": s.get("colorPrimaries"), "color_transfer": s.get("colorTrc"),
        "color_space": s.get("colorSpace"), "color_range": s.get("colorRange"),
        "dv_profile": int(s["DOVIProfile"]) if _bool(s.get("DOVIPresent")) and s.get("DOVIProfile") is not None else None,
        "dv_compat": int(s["DOVIBLCompatID"]) if s.get("DOVIBLCompatID") is not None else None,
        "hdr10plus": "hdr10+" in display.lower(), "title": s.get("title"), "display": display or None,
        "encoder": None,
    }


def _audio(s: dict) -> dict:
    return {
        "index": s.get("index"), "codec": s.get("codec"), "profile": s.get("profile"), "channels": s.get("channels"),
        "layout": s.get("audioChannelLayout"), "language": languages.normalize(s.get("languageCode") or s.get("languageTag")),
        "raw_language": s.get("languageCode"), "title": s.get("title"), "default": _bool(s.get("default")),
        "bitrate": int(s["bitrate"]) * 1000 if s.get("bitrate") else None,
        "display": " ".join(x for x in (s.get("displayTitle"), s.get("extendedDisplayTitle")) if x) or None,
    }


def _subtitle(s: dict) -> dict:
    return {
        "index": s.get("index"), "codec": s.get("codec") or s.get("format"),
        "language": languages.normalize(s.get("languageCode") or s.get("languageTag")), "raw_language": s.get("languageCode"),
        "title": s.get("title"), "default": _bool(s.get("default")), "forced": _bool(s.get("forced")),
        "sdh": _bool(s.get("hearingImpaired")),
    }


def parse_part(media: dict, part: dict) -> dict | None:
    streams = part.get("Stream") or []
    if not streams:
        return None   # Plex hasn't analysed this file yet
    video = next((_video(s) for s in streams if s.get("streamType") == 1), None)
    audio = [_audio(s) for s in streams if s.get("streamType") == 2]
    subs, sidecars = [], []
    for s in streams:
        if s.get("streamType") != 3:
            continue
        if s.get("key") and s.get("index") is None:   # external file next to the video
            sidecars.append({**_subtitle(s), "file": s.get("title") or None, "format": s.get("codec"), "external": True})
        else:
            subs.append(_subtitle(s))
    return {"container": "matroska" if (media.get("container") or "") == "mkv" else media.get("container"),
            "duration": (media.get("duration") or 0) / 1000 or None, "size": part.get("size"),
            "video": video, "audio": audio, "subtitles": subs, "sidecars": sidecars}


async def fill(rows: list[dict], job: jobs.Job | None = None, *, fresh: bool = False) -> set[int]:
    """Fill media_file rows from Plex. Returns the ids that were filled; the rest need ffprobe.

    Normally info read from the file itself is not replaced by Plex's copy, which can be older.
    With fresh=True (Plex just told us it processed the item) Plex's info is the newest there is
    and replaces whatever was stored."""
    conn = await library.plex_connection()
    if not fresh:
        rows = [r for r in rows if r.get("source") != "ffprobe"]
    if not conn or not rows:
        return set()
    plex = client_for(conn)
    mappings = await db.get_setting("path_mappings")
    keys = {r["id"]: r["plex_key"] for r in await db.fetchall("SELECT id, plex_key FROM item")}
    by_key: dict[str, list[dict]] = {}
    for r in rows:
        if r["item_id"] in keys:
            by_key.setdefault(keys[r["item_id"]], []).append(r)
    batches = [list(by_key)[i:i + BATCH] for i in range(0, len(by_key), BATCH)]
    filled: set[int] = set()
    sem = asyncio.Semaphore(PARALLEL)

    async def one(batch):
        async with sem:
            if job:
                await job.checkpoint()
            try:
                data = await plex.get(f"/library/metadata/{','.join(batch)}", timeout=120)
            except ServiceError as exc:
                if job:
                    await job.log("plex", f"Could not read media info for {len(batch)} titles: {exc}", level="warning")
                return
            for meta in (data or {}).get("MediaContainer", {}).get("Metadata", []) or []:
                wanted = {r["plex_path"]: r for r in by_key.get(str(meta.get("ratingKey")), [])}
                for media in meta.get("Media", []) or []:
                    for part in media.get("Part", []) or []:
                        r = wanted.get(part.get("file"))
                        info = parse_part(media, part) if r else None
                        if not info:
                            continue
                        await scanner.store(r["id"], local=map_path(r["plex_path"], mappings), size=info["size"],
                                            mtime=None, container=info["container"], duration=info["duration"],
                                            video=info["video"], audio=info["audio"], subtitles=info["subtitles"],
                                            sidecars=info["sidecars"], nlink=None, source="plex")
                        filled.add(r["id"])
            await db.commit()
            events.library_changed()
            if job:
                await job.advance(len(batch), message=f"Plex: {len(filled)} files read")

    await asyncio.gather(*(one(b) for b in batches))
    return filled


async def refresh_all(job: jobs.Job, only_missing=False):
    """Read media info for the whole library (or files that don't have Plex info yet) from Plex."""
    sql = "SELECT * FROM media_file" + (" WHERE source IS NULL OR source<>'plex'" if only_missing else "")
    rows = await db.fetchall(sql)
    items = len({r["item_id"] for r in rows})
    await job.set_total(items)
    await job.log("plex", f"Reading media info for {len(rows)} files from Plex – no disk access")
    filled = await fill(rows, job)
    msg = f"Media info from Plex: {len(filled)} of {len(rows)} files" + (
        f"; {len(rows) - len(filled)} not analysed by Plex yet" if len(filled) < len(rows) else "")
    await job.log("plex", msg, level="success")
    return msg


async def resync_all(job: jobs.Job):
    """Take Plex's media info for every file as the truth, replacing what Curatarr stored (even what it
    read from the files itself), then bring the subtitle lists up to date. No disk access for the
    video files; external subtitle files that changed are read again."""
    from . import subtitles
    rows = await db.fetchall("SELECT * FROM media_file")
    await job.set_total(len({r["item_id"] for r in rows}))
    await job.log("plex", f"Taking media info for {len(rows)} files from Plex (replacing what was stored)")
    filled = await fill(rows, job, fresh=True)
    await job.log("plex", f"Plex had media info for {len(filled)} of {len(rows)} files; updating subtitle lists")
    sub = await subtitles.analyse(job, mode="pending")
    return f"Synced {len(filled)} of {len(rows)} files with Plex. {sub}"
