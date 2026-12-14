"""File fixes: small, safe changes written into the media files themselves.

First fix: colour information. Many SDR files carry no colour primaries/transfer/matrix,
so Plex shows them as "unknown". For MKV, mkvpropedit writes the values into the track
header in place: the video stream is untouched (byte for byte) and it takes seconds.

Rules:
- Only files whose colour info is missing entirely, with no HDR/Dolby Vision data.
- 8-bit: tagged automatically. HD and up → BT.709; SD → BT.601 (PAL 576 / NTSC 480).
- 10-bit or more with nothing set: could be HDR with broken metadata, so "review", never automatic.
- Hard-linked files (still shared with the torrent client) are skipped until the link is gone.
- Non-MKV files can't be edited in place: "unsupported".
After a change Curatarr reads the file again and asks Plex to analyze and refresh the item.
"""
import asyncio
import json
import os
from pathlib import Path

from . import db, events, jobs, library, scanner
from .clients import ServiceError, client_for

BT709 = {"label": "BT.709 (HD)", "primaries": 1, "transfer": 1, "matrix": 1}
PAL = {"label": "BT.601 PAL (SD)", "primaries": 5, "transfer": 6, "matrix": 5}
NTSC = {"label": "BT.601 NTSC (SD)", "primaries": 6, "transfer": 6, "matrix": 6}


def classify_color(f: dict) -> dict | None:
    """None when the file doesn't need a colour fix."""
    v = f.get("video") or {}
    if f.get("probe_status") != "ok" or not v:
        return None
    if "color_transfer" not in v:
        return {"status": "rescan", "reason": "Scanned before colour info was recorded"}
    if v.get("hdr") or v.get("color_transfer") or v.get("color_primaries"):
        return None
    if f.get("fix_note") == "color-needs-remux":
        return {"status": "unsupported", "reason": "The video stream overrides the MKV header – needs a remux to fix"}
    if v.get("codec") == "av1":
        return {"status": "unsupported", "reason": "AV1 keeps colour info in the video stream – needs a remux to fix"}
    container = (f.get("container") or "").lower()
    if container != "matroska":
        return {"status": "unsupported", "reason": f"{container or 'This container'} can't be edited in place (MKV only)"}
    if (f.get("nlink") or 1) > 1:
        return {"status": "hardlinked", "reason": f"Shared with the torrent client ({f['nlink']} links)"}
    if (v.get("bits") or 8) > 8:
        return {"status": "review", "reason": f"{v.get('bits')}-bit with no colour info – could be HDR with broken metadata"}
    h, w = v.get("height") or 0, v.get("width") or 0
    if h >= 700 or w >= 1200:
        target = BT709
    elif h in range(560, 600):
        target = PAL
    else:
        target = NTSC
    return {"status": "fixable", "reason": "No colour info, 8-bit SDR", "target": target}


async def _files():
    rows = await db.fetchall("""
        SELECT mf.id, mf.item_id, mf.plex_path, mf.local_path, mf.container, mf.video, mf.probe_status, mf.nlink, mf.fix_note,
               mf.size, i.title, i.year, i.kind, i.season, i.episode, i.plex_thumb,
               coalesce(p.title, '') AS show_title, coalesce(p.id, i.id) AS poster_id
        FROM media_file mf JOIN item i ON i.id = mf.item_id LEFT JOIN item p ON p.id = i.parent_id""")
    for r in rows:
        r["video"] = json.loads(r["video"]) if r["video"] else None
    return rows


async def color_overview(status: str | None = None, limit=200):
    counts = {"fixable": 0, "review": 0, "hardlinked": 0, "unsupported": 0, "rescan": 0}
    items = []
    for f in await _files():
        c = classify_color(f)
        if not c:
            continue
        counts[c["status"]] += 1
        if status and c["status"] != status:
            continue
        if len(items) < limit:
            v = f["video"] or {}
            items.append({"file_id": f["id"], "item_id": f["item_id"], "poster_id": f["poster_id"],
                          "title": f["show_title"] or f["title"],
                          "subtitle": (f"S{f['season']:02d}E{f['episode']:02d} · {f['title']}" if f["kind"] == "episode" else (str(f["year"]) if f["year"] else "")),
                          "file": Path(f["plex_path"]).name, "video": f"{v.get('codec')} {v.get('width')}×{v.get('height')} {v.get('bits') or '?'}-bit",
                          **c})
    return {"counts": counts, "items": items}


COLOR_PROPS = ("color-primaries", "color-transfer-characteristics", "color-matrix-coefficients")


async def _mkvpropedit(path: str, target: dict | None):
    """Set the colour properties, or remove them again when target is None."""
    if target:
        values = (target["primaries"], target["transfer"], target["matrix"])
        args = [a for prop, v in zip(COLOR_PROPS, values) for a in ("--set", f"{prop}={v}")]
    else:
        args = [a for prop in COLOR_PROPS for a in ("--delete", prop)]
    proc = await asyncio.create_subprocess_exec(
        "mkvpropedit", path, "--edit", "track:v1", *args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await proc.communicate()
    if proc.returncode not in (0, 1):   # 1 = warnings
        raise RuntimeError((err or out).decode(errors="replace").strip()[:300])


async def tell_plex(item_ids: set[int], job_id=None):
    """Ask Plex to re-read the changed files (analyze) and refresh the items (metadata and subtitle files)."""
    conn = await library.plex_connection()
    if not conn:
        return
    plex = client_for(conn)
    for item_id in item_ids:
        row = await db.fetchone("SELECT plex_key, title FROM item WHERE id=?", (item_id,))
        if not row:
            continue
        try:
            await plex.analyze(row["plex_key"], item_id=item_id, job_id=job_id,
                               describe=f"Plex: analyze “{row['title']}”")
            # refresh too: Plex then also picks up added or removed subtitle files next to the video
            await plex.refresh(row["plex_key"], item_id=item_id, job_id=job_id,
                               describe=f"Plex: refresh “{row['title']}”")
        except ServiceError:
            pass


async def apply_color(job: jobs.Job, file_ids: list[int] | None = None):
    mappings = await db.get_setting("path_mappings")
    files = [f for f in await _files() if file_ids is None or f["id"] in file_ids]
    todo = [(f, c) for f in files if (c := classify_color(f)) and c["status"] == "fixable"]
    await job.set_total(len(todo))
    if not todo:
        return "Nothing to fix"
    done = skipped = failed = reverted = 0
    for f, c in todo:
        await job.checkpoint()
        path = f["local_path"]
        name = Path(f["plex_path"]).name
        try:
            st = os.stat(path)
        except (OSError, TypeError):
            failed += 1
            await job.log("curatarr", f"{name}: file not reachable", level="error", item_id=f["item_id"])
            await job.advance()
            continue
        if st.st_nlink > 1:   # checked again right before writing
            await db.execute("UPDATE media_file SET nlink=? WHERE id=?", (st.st_nlink, f["id"]))
            skipped += 1
            await job.log("curatarr", f"{name}: skipped, still hard linked", level="warning", item_id=f["item_id"])
            await job.advance()
            continue
        if not os.access(path, os.W_OK):
            raise PermissionError("The media folder is read-only. In the container settings, set /media to Read/Write.")
        try:
            await _mkvpropedit(path, c["target"])
        except Exception as exc:  # noqa: BLE001
            failed += 1
            await job.log("mkvpropedit", f"{name}: {exc}", level="error", item_id=f["item_id"])
            await job.advance()
            continue
        row = await db.fetchone("SELECT * FROM media_file WHERE id=?", (f["id"],))
        await scanner.probe_file(row, mappings, force=True, job_id=job.id)
        await db.commit()
        after = json.loads((await db.fetchone("SELECT video FROM media_file WHERE id=?", (f["id"],)))["video"] or "{}")
        ok = after.get("color_transfer") is not None
        if ok:
            done += 1
            await job.log("mkvpropedit", f"{name}: colour info set to {c['target']['label']}", level="success",
                          item_id=f["item_id"], detail={"primaries": after.get("color_primaries"),
                                                        "transfer": after.get("color_transfer"), "matrix": after.get("color_space")})
        else:
            # The video stream overrides the header, so the change has no effect: put the file back as it was.
            await _mkvpropedit(path, None)
            await db.execute("UPDATE media_file SET fix_note='color-needs-remux' WHERE id=?", (f["id"],))
            row = await db.fetchone("SELECT * FROM media_file WHERE id=?", (f["id"],))
            await scanner.probe_file(row, mappings, force=True, job_id=job.id)
            await db.commit()
            reverted += 1
            await job.log("mkvpropedit", f"{name}: the video stream overrides the MKV header, so the change was undone. "
                          "Needs a remux to fix.", level="warning", item_id=f["item_id"])
            await job.advance(message=name)
            continue
        await tell_plex({f["item_id"]}, job.id)
        events.item_changed(f["item_id"])
        await job.advance(message=name)
    events.library_changed()
    msg = (f"Colour info: {done} fixed, {skipped} skipped (hard links), {failed} failed"
           + (f", {reverted} undone (need remux)" if reverted else ""))
    await job.log("curatarr", msg, level="success" if not failed else "warning")
    return msg


async def rescan_for_color(job: jobs.Job):
    """Files scanned before colour info was recorded: take it from Plex (no disk access)."""
    from . import plexmedia
    ids = {f["id"] for f in await _files() if (c := classify_color(f)) and c["status"] == "rescan"}
    rows = [r for r in await db.fetchall("SELECT * FROM media_file") if r["id"] in ids]
    await job.set_total(len({r["item_id"] for r in rows}))
    filled = await plexmedia.fill(rows, job)
    return f"Colour info read from Plex for {len(filled)} of {len(rows)} files"
