"""Every subtitle a title has had, kept, so anything a program did can be compared and undone.

Before Curatarr or a program it calls changes, replaces or removes a subtitle, the text as it is now is
copied into /config/originals (compressed; the same text is stored once). That covers external files and
the text of embedded tracks, which are copied out before a track is ever removed from the video.

A subtitle you approve, or put back from here, is pinned: automation leaves it alone, and if another
program (Bazarr upgrading, say) overwrites it, the approved text is put back and the other one is kept
here for you to look at. A pin belongs to one video file: a new release starts over.
"""
from __future__ import annotations

import gzip
import hashlib
import os
from datetime import datetime, timezone
from pathlib import Path

from . import db, events
from .paths import map_path

SCHEMA = """
CREATE TABLE IF NOT EXISTS sub_version (
    id         INTEGER PRIMARY KEY,
    item_id    INTEGER NOT NULL,
    language   TEXT,
    origin     TEXT NOT NULL,          -- embedded | external
    name       TEXT NOT NULL,          -- file name, or the track number for an embedded one
    video      TEXT,                   -- the video file's name without its extension
    label      TEXT NOT NULL,          -- what it is, in words
    how        TEXT,                   -- what was done to get it (null: as it was found)
    sha        TEXT NOT NULL,
    path       TEXT NOT NULL,          -- the kept copy
    format     TEXT,
    lines      INTEGER,
    sdh        INTEGER NOT NULL DEFAULT 0,
    forced     INTEGER NOT NULL DEFAULT 0,
    duration   REAL,                   -- of the video it belonged to, to know if it still can be used for timing
    at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS sub_version_item ON sub_version(item_id, language);
CREATE TABLE IF NOT EXISTS sub_pin (
    item_id  INTEGER NOT NULL,
    language TEXT NOT NULL,
    name     TEXT NOT NULL,            -- the file next to the video
    sha      TEXT NOT NULL,
    size     INTEGER,
    mtime    REAL,
    by       TEXT NOT NULL,            -- you | curatarr
    at       TEXT NOT NULL,
    PRIMARY KEY (item_id, language)
);
"""

LANG = {"sv": "Swedish", "en": "English"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _root() -> Path:
    from .db import CONFIG_DIR
    return CONFIG_DIR / "originals"


def sha_of(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()[:24]


async def video_of(item_id: int) -> tuple[dict, Path] | None:
    """The title's video file and where it is here (the first one, when there are several)."""
    for f in await db.fetchall("SELECT * FROM media_file WHERE item_id=? ORDER BY id", (item_id,)):
        p = f.get("local_path") or map_path(f["plex_path"], await db.get_setting("path_mappings"))
        if p:
            return f, Path(p)
    return None


def _flags(sub: dict) -> str:
    return (", hearing-impaired" if sub.get("sdh") else "") + (", forced" if sub.get("forced") else "")


async def keep(item_id: int, language: str | None, raw: bytes, *, origin: str, name: str, label: str, how: str | None = None,
               video: str | None = None, duration: float | None = None, sdh=False, forced=False, fmt: str = "srt") -> int:
    """Keep this text. The same text under the same name is kept once; a later 'how' fills in a missing one."""
    sha = sha_of(raw)
    old = await db.fetchone("SELECT id, how FROM sub_version WHERE item_id=? AND sha=? AND origin=? AND name=? AND video IS ?",
                            (item_id, sha, origin, name, video))
    if old:
        if how and not old["how"]:
            await db.execute("UPDATE sub_version SET how=? WHERE id=?", (how, old["id"]))
        return old["id"]
    path = _root() / str(item_id) / f"{sha}.gz"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(gzip.compress(raw, 6))
        os.replace(tmp, path)
    from .subfix import _cues_from_text
    return await db.execute(
        "INSERT INTO sub_version (item_id, language, origin, name, video, label, how, sha, path, format, lines, sdh, forced, duration, at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (item_id, language, origin, name, video, label, how, sha, str(path), fmt, len(_cues_from_text(_decode(raw))),
         int(bool(sdh)), int(bool(forced)), duration, _now()))


def _decode(raw: bytes) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", "replace")


async def keep_file(item_id: int, path: Path, how: str | None = None) -> int | None:
    """Keep an external subtitle as it is on disk now."""
    if not path.exists():
        return None
    row = await db.fetchone("SELECT * FROM subtitle WHERE item_id=? AND kind='external' AND ref=?", (item_id, path.name)) or {}
    got = await video_of(item_id)
    lang = row.get("language") or next((t for t in path.name.lower().split(".")[::-1] if t in LANG), None)
    return await keep(item_id, lang, path.read_bytes(), origin="external", name=path.name, how=how,
                      label=f"File {path.name}", video=got[1].stem if got else None, duration=(got[0].get("duration") if got else None),
                      sdh=row.get("sdh"), forced=row.get("forced"), fmt=path.suffix.lower().lstrip(".") or "srt")


async def keep_all(item_id: int) -> int:
    """Keep everything the title has now: external text files, and embedded tracks whose text has been read."""
    got = await video_of(item_id)
    if not got:
        return 0
    f, video = got
    n = 0
    for s in await db.fetchall("SELECT * FROM subtitle WHERE item_id=? AND media_file_id=?", (item_id, f["id"])):
        if s["kind"] == "external":
            p = video.parent / s["ref"]
            if p.suffix.lower() in (".srt", ".ass", ".ssa", ".vtt") and p.exists():
                n += bool(await keep_file(item_id, p))
        elif s.get("cache_path") and s["status"] == "ok" and Path(s["cache_path"]).exists():
            t = f" “{s['title']}”" if s.get("title") else ""
            await keep(item_id, s["language"], Path(s["cache_path"]).read_bytes(), origin="embedded", name=str(s["ref"]),
                       label=f"Track {int(s['ref']) + 1} inside the video{t}{_flags(s)}", video=video.stem,
                       duration=f.get("duration"), sdh=s["sdh"], forced=s["forced"])
            n += 1
    return n


def _raw(v: dict) -> bytes:
    p = Path(v["path"])
    if not p.exists():
        raise LookupError("The kept copy is gone")
    return gzip.decompress(p.read_bytes())


async def _get(version_id: int) -> dict:
    v = await db.fetchone("SELECT * FROM sub_version WHERE id=?", (version_id,))
    if not v:
        raise LookupError("Version not found")
    return v


async def as_references(item_id: int, duration: float | None) -> list[dict]:
    """Embedded tracks that were in this video before they were removed: still the best thing to time against.
    Trusted only while the video is as long as it was, to the frame or so."""
    out = []
    if not duration:
        return out
    for v in await db.fetchall("SELECT * FROM sub_version WHERE item_id=? AND origin='embedded' AND forced=0 ORDER BY id DESC", (item_id,)):
        diff = abs((v["duration"] or 0) - duration)
        if diff > 2 or not Path(v["path"]).exists():
            continue
        p = _root() / str(item_id) / f"{v['sha']}.srt"      # the tools read plain files
        if not p.exists():
            p.write_bytes(_raw(v))
        out.append({"path": p, "name": f"{(v['language'] or '').upper()} track that was in the video", "trusted": diff < 0.1})
    return out[:3]


async def restamp(item_id: int, old: float | None, new: float | None):
    """Curatarr rewrote the video itself (same pictures): what was timed to it still is."""
    if old and new and old != new:
        await db.execute("UPDATE sub_version SET duration=? WHERE item_id=? AND abs(duration-?)<0.1", (new, item_id, old))


# ---------------------------------------------------------------- pins

async def pin(item_id: int, language: str, path: Path, by: str):
    raw = path.read_bytes()
    st = path.stat()
    await keep_file(item_id, path)
    await db.execute("INSERT INTO sub_pin (item_id, language, name, sha, size, mtime, by, at) VALUES (?,?,?,?,?,?,?,?) "
                     "ON CONFLICT(item_id, language) DO UPDATE SET name=excluded.name, sha=excluded.sha, size=excluded.size, "
                     "mtime=excluded.mtime, by=excluded.by, at=excluded.at",
                     (item_id, language, path.name, sha_of(raw), st.st_size, st.st_mtime, by, _now()))


async def unpin(item_id: int, language: str | None = None):
    await db.execute("DELETE FROM sub_pin WHERE item_id=?" + (" AND language=?" if language else ""),
                     (item_id, language) if language else (item_id,))


async def pins(item_id: int) -> dict[str, dict]:
    return {p["language"]: p for p in await db.fetchall("SELECT * FROM sub_pin WHERE item_id=?", (item_id,))}


async def guard(item_id: int) -> list[str]:
    """Pinned subtitles must still be what was pinned. Returns what was put back, in words."""
    out = []
    got = await video_of(item_id)
    if not got:
        return out
    f, video = got
    for lang, p in (await pins(item_id)).items():
        if not p["name"].startswith(video.stem + "."):
            await unpin(item_id, lang)              # another release: what was approved doesn't belong to it
            continue
        if not video.parent.exists():
            continue
        path = video.parent / p["name"]
        if path.exists():
            st = path.stat()
            if (st.st_size, st.st_mtime) == (p["size"], p["mtime"]):
                await _approve_row(item_id, p)
                continue
            if sha_of(path.read_bytes()) == p["sha"]:
                await db.execute("UPDATE sub_pin SET size=?, mtime=? WHERE item_id=? AND language=?", (st.st_size, st.st_mtime, item_id, lang))
                await _approve_row(item_id, p)
                continue
            await keep_file(item_id, path, how="Written by another program over the approved one")
        v = await db.fetchone("SELECT * FROM sub_version WHERE item_id=? AND sha=? ORDER BY id DESC LIMIT 1", (item_id, p["sha"]))
        if not v:
            continue
        existed = path.exists()
        await _write(path, _raw(v))
        await pin(item_id, lang, path, p["by"])
        msg = f"{path.name} was {'changed' if existed else 'removed'} by another program; the approved one is back"
        await events.log("subtitles", msg, level="warning", item_id=item_id)
        out.append(msg)
    return out


async def guard_all(job) -> int:
    """Every approved file, once a night."""
    n = 0
    for r in await db.fetchall("SELECT DISTINCT item_id FROM sub_pin"):
        await job.checkpoint()
        try:
            n += len(await guard(r["item_id"]))
        except OSError as e:
            await job.log("subtitles", f"Couldn't check an approved subtitle: {e}", level="warning", item_id=r["item_id"])
    return n


async def _approve_row(item_id: int, p: dict):
    """The subtitle's row can be new (Plex listed the file under another name for a while): approve it again."""
    await db.execute("UPDATE subtitle SET approved_at=?, approved_size=size, approved_mtime=mtime WHERE item_id=? AND kind='external' "
                     "AND ref=? AND size=? AND (approved_at IS NULL OR approved_mtime IS NOT mtime)", (p["at"], item_id, p["name"], p["size"]))


async def _write(path: Path, raw: bytes):
    tmp = path.with_name(path.name + ".curatarr-tmp")
    tmp.write_bytes(raw)
    if path.exists():
        st = path.stat()
        os.chmod(tmp, st.st_mode & 0o7777)
    os.replace(tmp, path)


# ---------------------------------------------------------------- for you

async def listing(item_id: int) -> list[dict]:
    """Every kept version, newest first, with which one is in use now."""
    await _import_backups(item_id)
    got = await video_of(item_id)
    rows = await db.fetchall("SELECT * FROM sub_version WHERE item_id=? ORDER BY id DESC", (item_id,))
    now: dict[str, str] = {}
    if got and got[1].parent.exists():
        for s in await db.fetchall("SELECT ref FROM subtitle WHERE item_id=? AND kind='external'", (item_id,)):
            p = got[1].parent / s["ref"]
            if p.exists():
                now[s["ref"]] = sha_of(p.read_bytes())
    pinned = await pins(item_id)
    out = []
    for r in rows:
        out.append({k: r[k] for k in ("id", "language", "origin", "name", "label", "how", "lines", "at", "format")} | {
            "sdh": bool(r["sdh"]), "forced": bool(r["forced"]), "in_use": r["origin"] == "external" and now.get(r["name"]) == r["sha"],
            "approved": bool(pinned.get(r["language"] or "") and pinned[r["language"]]["sha"] == r["sha"] and r["origin"] == "external"),
            "other_release": bool(got and r["video"] and r["video"] != got[1].stem)})
    return out


async def _import_backups(item_id: int):
    """Originals saved by earlier versions of Curatarr (/config/backup) join the list."""
    got = await video_of(item_id)
    for r in await db.fetchall("SELECT backup, target, language FROM subfix WHERE item_id=? AND backup IS NOT NULL", (item_id,)):
        p, name = Path(r["backup"]), Path(r["target"]).name
        if p.exists():
            lang = next((t for t in name.lower().split(".")[::-1] if t in LANG), None)
            await keep(item_id, lang, p.read_bytes(), origin="external", name=name, label=f"File {name}",
                       video=got[1].stem if got else None, duration=got[0].get("duration") if got else None)


async def compare(old_id: int, new_id: int) -> dict:
    """What differs between two versions: lines, and how the timing moved."""
    from .subfix import _cues_from_text, diff_cues, split_sections
    a, b = await _get(old_id), await _get(new_id)
    ca, cb = _cues_from_text(_decode(_raw(a))), _cues_from_text(_decode(_raw(b)))
    changes = diff_cues(ca, cb, limit=2000)
    at_b: dict[str, list[float]] = {}
    for s, _, t in cb:
        at_b.setdefault(t, []).append(s)
    pairs = [(s, at_b[t][0]) for s, _, t in ca if len(at_b.get(t, [])) == 1 and sum(1 for x in ca if x[2] == t) == 1]
    moved = sorted(round(y - x, 2) for x, y in pairs)
    shift = moved[len(moved) // 2] if moved else None
    parts = split_sections([(x, x, "") for x, _ in pairs], [(y, y, "") for _, y in pairs]) if len(pairs) > 10 else []
    pairs.sort()
    return {"at_start": round(pairs[0][1] - pairs[0][0], 1) if pairs else None, "at_end": round(pairs[-1][1] - pairs[-1][0], 1) if pairs else None,
            "old": {"id": a["id"], "label": a["label"], "lines": len(ca)}, "new": {"id": b["id"], "label": b["label"], "lines": len(cb)},
            "removed": sum(1 for c in changes if c["new"] is None), "added": sum(1 for c in changes if c["old"] is None),
            "edited": sum(1 for c in changes if c["old"] is not None and c["new"] is not None),
            "shift": shift, "drift": round(moved[-1] - moved[0], 2) if moved else None, "parts": len(parts), "changes": changes}


async def restore(version_id: int) -> dict:
    """Use this version: it becomes the title's subtitle in its language, and stays (pinned by you)."""
    v = await _get(version_id)
    got = await video_of(v["item_id"])
    if not got or not got[1].parent.exists():
        raise LookupError("The video's folder is not reachable inside the container")
    lang = v["language"]
    if not lang:
        raise LookupError("The language of this version isn't known")
    raw = _raw(v)
    if (v["format"] or "srt") != "srt":
        import pysubs2
        raw = pysubs2.SSAFile.from_string(_decode(raw)).to_string("srt").encode()
    target = got[1].parent / f"{got[1].stem}.{lang}.srt"
    await keep_file(v["item_id"], target)
    await _write(target, raw)
    await keep_file(v["item_id"], target, how=v["how"] or f"You chose: {v['label'][0].lower()}{v['label'][1:]}")
    await db.execute("UPDATE subfix SET status='rejected' WHERE item_id=? AND target=? AND status IN ('pending','applied')",
                     (v["item_id"], str(target)))
    await pin(v["item_id"], lang, target, "you")
    from . import subfix, subtitles
    f = await db.fetchone("SELECT * FROM media_file WHERE id=?", (got[0]["id"],))
    await subtitles.inventory_file(f, await db.get_setting("path_mappings"), force=True)
    await db.commit()
    await guard(v["item_id"])
    await events.log("subtitles", f"{target.name}: you chose “{v['label']}”" + (f" ({v['how']})" if v["how"] else ""),
                     level="success", item_id=v["item_id"])
    await subfix._after_write(v["item_id"])
    events.item_changed(v["item_id"])
    return {"ok": True, "name": target.name}
