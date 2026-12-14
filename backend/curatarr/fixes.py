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
HDR10 = {"label": "HDR10 (BT.2020, PQ)", "primaries": 9, "transfer": 16, "matrix": 9}
HLG = {"label": "HLG (BT.2020)", "primaries": 9, "transfer": 18, "matrix": 9}
# Bitstream filters that rewrite only the colour fields of the stream's parameter sets.
REMUX_BSF = {"hevc": ("hevc_metadata", "colour_primaries", "transfer_characteristics", "matrix_coefficients"),
             "h264": ("h264_metadata", "colour_primaries", "transfer_characteristics", "matrix_coefficients"),
             "av1": ("av1_metadata", "color_primaries", "transfer_characteristics", "matrix_coefficients")}
HDR_PROPS = ("max-content-light", "max-frame-light", "max-luminance", "min-luminance",
             "chromaticity-coordinates-red-x", "chromaticity-coordinates-red-y", "chromaticity-coordinates-green-x",
             "chromaticity-coordinates-green-y", "chromaticity-coordinates-blue-x", "chromaticity-coordinates-blue-y",
             "white-coordinates-x", "white-coordinates-y")


def _color_target(v: dict) -> tuple[dict | None, str]:
    """What the colour info should be, from what the file shows. (None, why) when more must be read first."""
    h, w = v.get("height") or 0, v.get("width") or 0
    if (v.get("bits") or 8) > 8:
        deep = v.get("deep") or {}
        if not deep.get("read"):
            return None, f"{v.get('bits')}-bit with no colour info – read the HDR details first"
        if deep.get("transfer") == "arib-std-b67":
            return HLG, "HLG in the video stream but no colour info in the header"
        if deep.get("mastering") or deep.get("light") or deep.get("hdr10plus") or deep.get("dv_rpu") or deep.get("transfer") == "smpte2084":
            return ({**HDR10, "mastering": deep.get("mastering"), "light": deep.get("light")},
                    "HDR10 metadata in the video frames but no colour info in the header")
        reason = f"{v.get('bits')}-bit SDR (no HDR metadata in the frames)"
    else:
        reason = "No colour info, 8-bit SDR"
    if h >= 700 or w >= 1200:
        return BT709, reason
    if h in range(560, 600):
        return PAL, reason
    return NTSC, reason


def classify_color(f: dict) -> dict | None:
    """None when the file doesn't need a colour fix."""
    v = f.get("video") or {}
    if f.get("probe_status") != "ok" or not v:
        return None
    if "color_transfer" not in v:
        return {"status": "rescan", "reason": "Scanned before colour info was recorded"}
    if v.get("hdr") or v.get("color_transfer") or v.get("color_primaries"):
        return None
    target, reason = _color_target(v)
    if target is None:
        return {"status": "rescan", "reason": reason}
    container = (f.get("container") or "").lower()
    remuxable = container == "matroska" and v.get("codec") in REMUX_BSF
    if f.get("fix_note") == "color-needs-remux" or v.get("codec") == "av1":
        why = ("The video stream overrides the MKV header" if v.get("codec") != "av1" else "AV1 keeps colour info in the video stream")
        if remuxable:
            return {"status": "remux", "reason": f"{why} – fixable with a lossless remux ({reason})", "target": target}
        return {"status": "unsupported", "reason": f"{why} – needs a remux to fix", "target": target}
    if container != "matroska":
        return {"status": "unsupported", "reason": f"{container or 'This container'} can't be edited in place (MKV only)"}
    if (f.get("nlink") or 1) > 1:
        return {"status": "hardlinked", "reason": f"Shared with the torrent client ({f['nlink']} links)"}
    return {"status": "fixable", "reason": reason, "target": target}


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
    counts = {"fixable": 0, "remux": 0, "review": 0, "hardlinked": 0, "unsupported": 0, "rescan": 0}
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
    """Set the colour properties (and for HDR10 the mastering display and light levels the frames
    carry), or remove them again when target is None."""
    if target:
        values = (target["primaries"], target["transfer"], target["matrix"])
        args = [a for prop, v in zip(COLOR_PROPS, values) for a in ("--set", f"{prop}={v}")]
        m, light = target.get("mastering") or {}, target.get("light") or {}
        extra = {"max-content-light": light.get("max_cll"), "max-frame-light": light.get("max_fall"),
                 "max-luminance": m.get("max_luminance"), "min-luminance": m.get("min_luminance"),
                 "chromaticity-coordinates-red-x": m.get("red_x"), "chromaticity-coordinates-red-y": m.get("red_y"),
                 "chromaticity-coordinates-green-x": m.get("green_x"), "chromaticity-coordinates-green-y": m.get("green_y"),
                 "chromaticity-coordinates-blue-x": m.get("blue_x"), "chromaticity-coordinates-blue-y": m.get("blue_y"),
                 "white-coordinates-x": m.get("white_point_x"), "white-coordinates-y": m.get("white_point_y")}
        args += [a for prop, v in extra.items() if v not in (None, 0) for a in ("--set", f"{prop}={v}")]
    else:
        args = [a for prop in COLOR_PROPS + HDR_PROPS for a in ("--delete", prop)]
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
    """Files that need more info before the colour rules can decide: colour info from Plex (no disk
    access) for files scanned before it was recorded, and the HDR details from the first frames
    for 10-bit files."""
    from . import plexmedia
    need = [(f, c) for f in await _files() if (c := classify_color(f)) and c["status"] == "rescan"]
    plex_ids = {f["id"] for f, c in need if "HDR details" not in c["reason"]}
    msgs = []
    if plex_ids:
        rows = [r for r in await db.fetchall("SELECT * FROM media_file") if r["id"] in plex_ids]
        await job.set_total(len({r["item_id"] for r in rows}))
        filled = await plexmedia.fill(rows, job)
        msgs.append(f"colour info read from Plex for {len(filled)} of {len(rows)} files")
    if any("HDR details" in c["reason"] for _, c in need):
        msgs.append(await scanner.read_hdr_details(job))
    return "; ".join(msgs) or "Nothing to read"

async def _packets(path: str) -> tuple[int, float, int]:
    """Number of video packets and the video duration, for comparing before and after a remux."""
    proc = await asyncio.create_subprocess_exec(
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries",
        "stream=nb_read_packets:format=duration,nb_streams", "-of", "json", path,
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, _ = await proc.communicate()
    d = json.loads(out or b"{}")
    st = (d.get("streams") or [{}])[0]
    return int(st.get("nb_read_packets") or 0), float((d.get("format") or {}).get("duration") or 0), int((d.get("format") or {}).get("nb_streams") or 0)


async def remux_color(job: jobs.Job, file_ids: list[int] | None = None):
    """Colour info for files whose video stream overrides the MKV header: a lossless remux where
    ffmpeg's *_metadata filter rewrites only the colour fields of the stream's parameter sets. The
    picture is copied bit for bit. Written to a temporary file next to the original, checked (colour
    now right, same number of streams and video packets, same length), and only then put in its place."""
    import shutil
    mappings = await db.get_setting("path_mappings")
    files = [f for f in await _files() if file_ids is None or f["id"] in file_ids]
    todo = [(f, c) for f in files if (c := classify_color(f)) and c["status"] == "remux"]
    await job.set_total(len(todo))
    done = failed = skipped = 0
    for f, c in todo:
        await job.checkpoint()
        path, name = f["local_path"], Path(f["plex_path"]).name
        tmp = Path(path).with_name(f".{Path(path).stem}.curatarr-tmp.mkv")
        try:
            st = os.stat(path)
            if st.st_nlink > 1:
                skipped += 1
                await job.log("curatarr", f"{name}: skipped, still hard linked", level="warning", item_id=f["item_id"])
                await job.advance()
                continue
            if shutil.disk_usage(Path(path).parent).free < st.st_size + 2 * 1024 ** 3:
                raise RuntimeError("not enough free space next to the file for the remux")
            bsf, p_key, t_key, m_key = REMUX_BSF[f["video"]["codec"]]
            t = c["target"]
            await job.message(f"{name}: remuxing")
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg", "-nostdin", "-v", "error", "-y", "-i", path, "-map", "0", "-c", "copy",
                "-bsf:v", f"{bsf}={p_key}={t['primaries']}:{t_key}={t['transfer']}:{m_key}={t['matrix']}", str(tmp),
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            _, err = await proc.communicate()
            if proc.returncode != 0:
                raise RuntimeError(err.decode(errors="replace").strip()[-300:] or "ffmpeg failed")
            if t.get("mastering") or t.get("light"):
                await _mkvpropedit(str(tmp), t)          # the HDR10 values into the MKV header too
            before, after = await _packets(path), await _packets(str(tmp))
            probe = scanner.parse_probe(await scanner.ffprobe(str(tmp)))["video"] or {}
            if probe.get("color_transfer") is None:
                raise RuntimeError("the colour info still doesn't show after the remux")
            if before[0] != after[0] or before[2] != after[2] or abs(before[1] - after[1]) > 1:
                raise RuntimeError(f"the remux differs from the original ({before} vs {after})")
            os.replace(tmp, path)
        except Exception as exc:  # noqa: BLE001
            tmp.unlink(missing_ok=True)
            failed += 1
            await job.log("ffmpeg", f"{name}: colour remux failed, the original is untouched: {exc}", level="error", item_id=f["item_id"])
            await job.advance()
            continue
        await db.execute("UPDATE media_file SET fix_note=NULL WHERE id=?", (f["id"],))
        row = await db.fetchone("SELECT * FROM media_file WHERE id=?", (f["id"],))
        await scanner.probe_file(row, mappings, force=True, job_id=job.id)
        await db.commit()
        done += 1
        await job.log("ffmpeg", f"{name}: colour info set to {c['target']['label']} with a lossless remux", level="success", item_id=f["item_id"])
        await tell_plex({f["item_id"]}, job.id)
        events.item_changed(f["item_id"])
        await job.advance(message=name)
    events.library_changed()
    return f"Colour remux: {done} fixed" + (f", {skipped} skipped (hard links)" if skipped else "") + (f", {failed} failed" if failed else "")
