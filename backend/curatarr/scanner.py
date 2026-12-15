"""Technical scan with ffprobe: video, audio and subtitle tracks plus external subtitle files.

Disk friendly. Three modes:
- pending: only files that are new, or whose size Plex reports as changed. No other file or
  folder is touched, so sleeping disks stay asleep. Used by the periodic sync.
- verify:  stat every file and list every folder; ffprobe what changed. On request only.
- force:   ffprobe every file. On request only.
Live changes (Plex notifications, webhooks) probe just the affected item.
"""
import asyncio
import json
import os
import time
from pathlib import Path

from . import db, events, jobs, languages, standards
from .paths import map_path

SIDECAR_EXT = {".srt", ".ass", ".ssa", ".sub", ".idx", ".sup", ".vtt"}
FLAG_TOKENS = {"forced": "forced", "sdh": "sdh", "hi": "sdh", "cc": "sdh", "default": "default"}


async def ffprobe(path: str) -> dict:
    proc = await asyncio.create_subprocess_exec(
        "ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(err.decode(errors="replace").strip()[:300] or f"ffprobe exited {proc.returncode}")
    return json.loads(out)


def _ratio(v):
    """'13250/50000' → 0.265; numbers pass through."""
    try:
        if isinstance(v, str) and "/" in v:
            a, b = v.split("/")
            return float(a) / float(b) if float(b) else None
        return float(v)
    except (TypeError, ValueError):
        return None


async def deep_hdr(path: str) -> dict:
    """Read the first few frames for what the stream header doesn't show: HDR10's mastering display
    and light levels, HDR10+ dynamic metadata, Dolby Vision RPUs, and the transfer the frames carry.
    Only a handful of frames at the start are read, so it is quick even for a large remux."""
    proc = await asyncio.create_subprocess_exec(
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-read_intervals", "%+#8", "-show_frames",
        "-show_entries", "frame=color_transfer,color_primaries,color_space,side_data_list", "-print_format", "json", path,
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=120)
    except asyncio.TimeoutError:
        proc.kill()
        return {"read": False, "error": "timed out"}
    if proc.returncode != 0:
        return {"read": False, "error": err.decode(errors="replace").strip()[:200]}
    frames = json.loads(out or b"{}").get("frames") or []
    d = {"read": True, "frames": len(frames), "transfer": None, "primaries": None, "matrix": None,
         "mastering": None, "light": None, "hdr10plus": False, "dv_rpu": False}
    for f in frames:
        d["transfer"] = d["transfer"] or _known(f.get("color_transfer"))
        d["primaries"] = d["primaries"] or _known(f.get("color_primaries"))
        d["matrix"] = d["matrix"] or _known(f.get("color_space"))
        for sd in f.get("side_data_list") or []:
            t = sd.get("side_data_type") or ""
            if t.startswith("Mastering display") and not d["mastering"]:
                m = {k: _ratio(sd.get(k)) for k in ("red_x", "red_y", "green_x", "green_y", "blue_x", "blue_y",
                                                     "white_point_x", "white_point_y", "min_luminance", "max_luminance")}
                d["mastering"] = m if any(v for v in m.values()) else None
            elif t.startswith("Content light level") and not d["light"]:
                d["light"] = {"max_cll": sd.get("max_content"), "max_fall": sd.get("max_average")}
            elif "2094-40" in t or "HDR10+" in t:
                d["hdr10plus"] = True
            elif "Dolby Vision" in t and ("RPU" in t or "Metadata" in t):
                d["dv_rpu"] = True
    return d


TOOL_SECONDS = 20          # how much of the video stream the HDR tools look at


def _tool(name: str) -> str | None:
    import shutil
    return shutil.which(name, path=os.environ.get("CURATARR_BIN", "") + os.pathsep + os.environ.get("PATH", ""))


async def _pipe(path: str, tool_args: list[str], timeout: int = 300) -> tuple[int, str]:
    """The first seconds of the video stream as raw HEVC, piped into a tool, at the lowest priority.
    Nothing is written to disk but the tool's own small output."""
    import shlex
    ff = ["ffmpeg", "-nostdin", "-v", "error", "-t", str(TOOL_SECONDS), "-i", path, "-map", "0:v:0", "-c:v", "copy",
          "-bsf:v", "hevc_mp4toannexb", "-f", "hevc", "-"]
    prio = "ionice -c 3 nice -n 19 " if _tool("ionice") else "nice -n 19 "
    cmd = f"{prio}{shlex.join(ff)} 2>/dev/null | {shlex.join(tool_args)}"
    proc = await asyncio.create_subprocess_exec("sh", "-c", cmd, stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return 124, "timed out"
    return proc.returncode, (out or b"").decode(errors="replace")


def parse_dovi_summary(text: str) -> dict:
    """dovi_tool info --summary → profile, enhancement layer, CM version, mastering and light levels."""
    import re
    d: dict = {}
    if m := re.search(r"Profile:\s*(\d+)(?:\s*\((\w+)\))?", text):
        d["profile"] = int(m.group(1))
        if m.group(2):
            d["el"] = m.group(2).upper()           # FEL / MEL
    if m := re.search(r"DM version:\s*(\d+)\s*\(CM\s*(v[\d.]+)\)", text):
        d["dm_version"], d["cm_version"] = int(m.group(1)), m.group(2)
    if m := re.search(r"Frames:\s*(\d+)", text):
        d["frames"] = int(m.group(1))
    if m := re.search(r"Scene/shot count:\s*(\d+)", text):
        d["scenes"] = int(m.group(1))
    if m := re.search(r"RPU mastering display:\s*([\d.]+)/([\d.]+)\s*nits", text):
        d["mastering_min"], d["mastering_max"] = float(m.group(1)), float(m.group(2))
    if m := re.search(r"L6 metadata:.*?MaxCLL:\s*([\d.]+)\s*nits,\s*MaxFALL:\s*([\d.]+)", text):
        d["l6_max_cll"], d["l6_max_fall"] = float(m.group(1)), float(m.group(2))
    return d


async def hdr_tools(path: str, video: dict) -> dict:
    """dovi_tool and hdr10plus_tool on the first seconds of an HEVC stream: what ffprobe can't tell
    (Dolby Vision FEL/MEL and CM version; HDR10+ for certain, with its profile)."""
    out: dict = {}
    if video.get("codec") != "hevc":
        return out
    deep = video.get("deep") or {}
    tmp_dir = Path(os.environ.get("CURATARR_CONFIG", "/config")) / "cache" / "hdr"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tag = f"{os.getpid()}-{abs(hash(path))}"
    if (video.get("dv_profile") is not None or deep.get("dv_rpu")) and _tool("dovi_tool"):
        rpu = tmp_dir / f"{tag}.rpu"
        code, log = await _pipe(path, [_tool("dovi_tool"), "extract-rpu", "-", "-o", str(rpu)])
        if rpu.exists() and rpu.stat().st_size:
            proc = await asyncio.create_subprocess_exec(_tool("dovi_tool"), "info", "-i", str(rpu), "--summary",
                                                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            text = (await proc.communicate())[0].decode(errors="replace")
            out["dovi"] = parse_dovi_summary(text) or {"error": text.strip()[-200:]}
        else:
            out["dovi"] = {"error": (log.strip().splitlines() or ["no RPU found"])[-1][:200]}
        rpu.unlink(missing_ok=True)
    pq = (video.get("color_transfer") or deep.get("transfer")) == "smpte2084" or deep.get("mastering")
    if pq and _tool("hdr10plus_tool"):
        js = tmp_dir / f"{tag}.json"
        code, log = await _pipe(path, [_tool("hdr10plus_tool"), "extract", "-l", "300", "-", "-o", str(js)])
        if js.exists() and js.stat().st_size:
            try:
                meta = json.loads(js.read_text())
                out["hdr10plus_tool"] = {"present": True, "profile": (meta.get("JSONInfo") or {}).get("HDR10plusProfile"),
                                         "frames_read": len(meta.get("SceneInfo") or [])}
            except ValueError:
                out["hdr10plus_tool"] = {"present": True}
        else:
            out["hdr10plus_tool"] = {"present": False} if "doesn't contain" in log else {"present": False, "note": log.strip()[-200:]}
        js.unlink(missing_ok=True)
    out["tools_read"] = bool(out)
    return out


def needs_deep(video: dict | None) -> bool:
    """10-bit or more, or any HDR sign: worth reading the first frames."""
    if not video:
        return False
    return ((video.get("bits") or 8) > 8 or video.get("dv_profile") is not None
            or video.get("color_transfer") in ("smpte2084", "arib-std-b67"))


async def add_deep(video: dict, local: str) -> None:
    """ffprobe's look at the first frames, then dovi_tool and hdr10plus_tool where they apply.
    The tools' answer wins over ffprobe's where both say something (HDR10+)."""
    deep = await deep_hdr(local)
    video["deep"] = deep
    if not deep.get("read"):
        return
    try:
        deep.update(await hdr_tools(local, video))
    except Exception as e:  # noqa: BLE001 - the tools are extra; ffprobe's reading still counts
        deep["tools_error"] = str(e)[:200]
    if "hdr10plus_tool" in deep:
        deep["hdr10plus"] = bool(deep["hdr10plus_tool"].get("present"))
    video["hdr10plus"] = bool(deep.get("hdr10plus"))
    video.pop("dynamic_range", None)        # decided again with what the frames and tools showed
    video.pop("hdr", None)


def _needs_reading(v: dict) -> bool:
    """Not read yet, or read before dovi_tool/hdr10plus_tool were there while they would add something."""
    deep = v.get("deep") or {}
    if not deep.get("read"):
        return True
    if v.get("codec") != "hevc" or "tools_read" in deep:
        return False
    hdrish = v.get("dv_profile") is not None or deep.get("dv_rpu") or deep.get("mastering") \
        or (v.get("color_transfer") or deep.get("transfer")) == "smpte2084"
    return bool(hdrish and (_tool("dovi_tool") or _tool("hdr10plus_tool")))


async def read_hdr_details(job) -> str:
    """Files read before the HDR details were: read the first frames of each 10-bit/HDR file."""
    rows = [r for r in await db.fetchall("SELECT * FROM media_file WHERE probe_status='ok' AND local_path IS NOT NULL")
            if (v := json.loads(r["video"] or "{}")) and needs_deep(v) and _needs_reading(v)]
    await job.set_total(len(rows))
    found: dict[str, int] = {}
    failed = 0
    for r in rows:
        await job.checkpoint()
        video = json.loads(r["video"] or "{}")
        if not Path(r["local_path"]).exists():
            failed += 1
            await job.advance()
            continue
        await add_deep(video, r["local_path"])
        if not video["deep"].get("read"):
            failed += 1
        await store(r["id"], local=r["local_path"], size=r["size"], mtime=r["mtime"], container=r["container"],
                    duration=r["duration"], video=video, audio=json.loads(r["audio"] or "[]"),
                    subtitles=json.loads(r["subtitles"] or "[]"), sidecars=json.loads(r["sidecars"] or "[]"),
                    nlink=r.get("nlink"), source=r["source"])
        await db.commit()
        for f in video.get("hdr_formats") or ["SDR"]:
            found[f] = found.get(f, 0) + 1
        events.item_changed(r["item_id"])
        await job.advance(message=Path(r["local_path"]).name)
    events.library_changed()
    return (f"HDR details read for {len(rows) - failed} files: " + (", ".join(f"{n} {k}" for k, n in sorted(found.items(), key=lambda x: -x[1])) or "none")
            + (f"; {failed} couldn't be read" if failed else ""))


def hdr_formats(video: dict) -> list[str]:
    """Every HDR format the file carries, for display: e.g. ['Dolby Vision 8.1', 'HDR10+', 'HDR10']."""
    deep = video.get("deep") or {}
    out = []
    if video.get("dv_profile") is not None or deep.get("dv_rpu"):
        p, c = video.get("dv_profile"), video.get("dv_compat")
        dv = deep.get("dovi") or {}
        p = p if p is not None else dv.get("profile")
        label = "Dolby Vision" if p is None else f"Dolby Vision {p}" + (f".{c}" if c not in (None, 0) else "")
        if dv.get("el"):
            label += f" {dv['el']}"
        out.append(label)
    if deep.get("hdr10plus"):
        out.append("HDR10+")
    pq = (video.get("color_transfer") or deep.get("transfer")) == "smpte2084"
    if pq or deep.get("mastering") or deep.get("light"):
        out.append("HDR10")
    if (video.get("color_transfer") or deep.get("transfer")) == "arib-std-b67":
        out.append("HLG")
    return out


def _dovi(stream: dict):
    for sd in stream.get("side_data_list", []) or []:
        if "DOVI" in sd.get("side_data_type", "") or "Dolby Vision" in sd.get("side_data_type", ""):
            return sd.get("dv_profile"), sd.get("dv_bl_signal_compatibility_id")
    return None, None


def _known(v):
    return None if v in (None, "", "unknown", "unspecified", "reserved") else v


def _bits(pix_fmt, raw=None):
    try:
        if raw:
            return int(raw)
    except ValueError:
        pass
    if not pix_fmt:
        return None
    for b in (16, 12, 10):
        if f"p{b}" in pix_fmt:
            return b
    return 8


def _bitrate(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def parse_probe(data: dict) -> dict:
    fmt = data.get("format", {})
    video, audio, subs = None, [], []
    for s in data.get("streams", []):
        tags = {k.lower(): v for k, v in (s.get("tags") or {}).items()}
        disp = s.get("disposition") or {}
        ctype = s.get("codec_type")
        if ctype == "video" and not disp.get("attached_pic") and video is None:
            video = {
                "codec": s.get("codec_name"), "profile": s.get("profile"),
                "width": s.get("width"), "height": s.get("height"),
                "pix_fmt": s.get("pix_fmt"), "bits": _bits(s.get("pix_fmt"), s.get("bits_per_raw_sample")),
                "dv_profile": _dovi(s)[0], "dv_compat": _dovi(s)[1], "title": tags.get("title"),
                "encoder": standards.encoder_from(tags.get("encoder"), tags.get("title")),
                "color_primaries": _known(s.get("color_primaries")), "color_transfer": _known(s.get("color_transfer")),
                "color_space": _known(s.get("color_space")), "color_range": _known(s.get("color_range")),
                "bitrate": _bitrate(s.get("bit_rate") or tags.get("bps")),
                "fps": s.get("avg_frame_rate") or s.get("r_frame_rate"),
            }
        elif ctype == "audio":
            audio.append({
                "index": s.get("index"), "codec": s.get("codec_name"), "profile": s.get("profile"),
                "channels": s.get("channels"), "layout": s.get("channel_layout"),
                "language": languages.normalize(tags.get("language")), "raw_language": tags.get("language"),
                "title": tags.get("title"), "default": bool(disp.get("default")),
                "bitrate": _bitrate(s.get("bit_rate") or tags.get("bps")),
            })
        elif ctype == "subtitle":
            subs.append({
                "index": s.get("index"), "codec": s.get("codec_name"),
                "language": languages.normalize(tags.get("language")), "raw_language": tags.get("language"),
                "title": tags.get("title"), "default": bool(disp.get("default")),
                "forced": bool(disp.get("forced")) or "forced" in (tags.get("title") or "").lower(),
                "sdh": bool(disp.get("hearing_impaired")) or any(
                    t in (tags.get("title") or "").lower() for t in ("sdh", "hearing", "cc")),
            })
    return {
        "container": (fmt.get("format_name") or "").split(",")[0],
        "duration": float(fmt["duration"]) if fmt.get("duration") else None,
        "video": video, "audio": audio, "subtitles": subs,
    }


def find_sidecars(video_path: str) -> list[dict]:
    p = Path(video_path)
    stem = p.stem
    out = []
    try:
        entries = list(p.parent.iterdir())
    except OSError:
        return out
    for f in entries:
        if f.suffix.lower() not in SIDECAR_EXT or not f.name.startswith(stem + "."):
            continue
        tokens = f.name[len(stem) + 1:-len(f.suffix)].lower().split(".") if f.name != stem + f.suffix else []
        lang, flags = None, set()
        for t in tokens:
            if t in FLAG_TOKENS:
                flags.add(FLAG_TOKENS[t])
            elif lang is None and languages.is_language_token(t):
                lang = languages.normalize(t)
        try:
            st = f.stat()
            size, mtime = st.st_size, st.st_mtime
        except OSError:
            size = mtime = None
        out.append({"file": f.name, "format": f.suffix.lower()[1:], "language": lang,
                    "forced": "forced" in flags, "sdh": "sdh" in flags, "size": size, "mtime": mtime})
    return sorted(out, key=lambda s: s["file"])


def subtitle_languages(subtitles: list, sidecars: list) -> list[str]:
    """Languages with a full (non-forced) subtitle, embedded or external."""
    langs = {s["language"] for s in (subtitles or []) + (sidecars or []) if s.get("language") and not s.get("forced")}
    return sorted(langs)


async def probe_file(row: dict, mappings, *, force=False, job_id=None) -> str:
    """Probe one media_file row. Returns 'probed', 'unchanged', 'missing' or 'error'."""
    local = map_path(row["plex_path"], mappings)
    if not local or not os.path.exists(local):
        if row.get("probe_status") != "missing" or row.get("local_path") != local:
            await db.execute_nocommit("UPDATE media_file SET local_path=?, probe_status='missing', probe_error=? WHERE id=?",
                             (local, "File not reachable inside the container – check path mappings", row["id"]))
        return "missing"
    st = os.stat(local)
    sidecars = find_sidecars(local)
    unchanged = (not force and row.get("probe_status") == "ok" and row.get("size") == st.st_size
                 and row.get("mtime") == st.st_mtime)
    if unchanged:
        # Sidecars can appear without the video changing (Bazarr downloads), so refresh them anyway.
        old = json.loads(row.get("sidecars") or "[]")
        if old != sidecars:
            subs = json.loads(row.get("subtitles") or "[]")
            standards.normalise(None, None, subs, sidecars)
            d = standards.derived_columns(None, None, subs, sidecars)
            await db.execute_nocommit("UPDATE media_file SET sidecars=?, sub_langs=?, sub_all_langs=?, nlink=? WHERE id=?",
                             (json.dumps(sidecars), _langs_col(subs, sidecars), d["sub_all_langs"], st.st_nlink, row["id"]))
            return "probed"
        if row.get("nlink") != st.st_nlink:
            await db.execute_nocommit("UPDATE media_file SET nlink=? WHERE id=?", (st.st_nlink, row["id"]))
        return "unchanged"
    try:
        info = parse_probe(await ffprobe(local))
        if needs_deep(info["video"]):
            await add_deep(info["video"], local)
    except Exception as exc:  # noqa: BLE001
        await db.execute_nocommit("UPDATE media_file SET local_path=?, probe_status='error', probe_error=?, "
                         "probed_at=datetime('now') WHERE id=?", (local, str(exc), row["id"]))
        await events.log("ffprobe", f"Could not read {Path(local).name}: {exc}", level="error",
                         item_id=row["item_id"], job_id=job_id)
        return "error"
    await store(row["id"], local=local, size=st.st_size, mtime=st.st_mtime, container=info["container"],
                duration=info["duration"], video=info["video"], audio=info["audio"], subtitles=info["subtitles"],
                sidecars=sidecars, nlink=st.st_nlink, source="ffprobe")
    return "probed"


# Items whose Plex info turned out to differ from the file; Plex is asked to analyze them.
plex_stale: set[int] = set()


def _signature(audio, subtitles):
    return (sorted((a.get("language") or "", a.get("codec") or "") for a in audio or []),
            sorted((s.get("language") or "", bool(s.get("forced"))) for s in subtitles or []))


async def store(file_id, *, local, size, mtime, container, duration, video, audio, subtitles, sidecars, nlink, source):
    """Write track info and the derived columns used for filtering. Caller commits."""
    if source == "ffprobe":
        old = await db.fetchone("SELECT item_id, source, audio, subtitles FROM media_file WHERE id=?", (file_id,))
        if old and old["source"] == "plex" and _signature(json.loads(old["audio"] or "[]"), json.loads(old["subtitles"] or "[]")) \
                != _signature(audio, subtitles):
            plex_stale.add(old["item_id"])
    if video:
        video["hdr_formats"] = hdr_formats(video)
    standards.normalise(video, audio, subtitles, sidecars)
    d = standards.derived_columns(video, audio, subtitles, sidecars)
    await db.execute_nocommit(
        "UPDATE media_file SET local_path=coalesce(?, local_path), size=coalesce(?, size), mtime=coalesce(?, mtime), "
        "container=?, duration=?, video=?, audio=?, subtitles=?, sidecars=?, sub_langs=?, nlink=coalesce(?, nlink), "
        "source=?, video_codec=?, resolution=?, dynamic_range=?, audio_best=?, audio_langs=?, sub_all_langs=?, "
        "probe_status='ok', probe_error=NULL, probed_at=datetime('now'), "
        "verified_at=CASE WHEN ?='ffprobe' THEN datetime('now') ELSE verified_at END WHERE id=?",
        (local, size, mtime, container, duration, json.dumps(video), json.dumps(audio), json.dumps(subtitles),
         json.dumps(sidecars), _langs_col(subtitles, sidecars), nlink, source, d["video_codec"], d["resolution"],
         d["dynamic_range"], d["audio_best"], d["audio_langs"], d["sub_all_langs"], source, file_id))


async def tell_plex_about_stale(job=None):
    """Plex had outdated track info for these items: ask it to analyze them again."""
    if not plex_stale:
        return 0
    from . import fixes
    items = set(plex_stale)
    plex_stale.clear()
    if job:
        await job.log("plex", f"Plex had outdated track info for {len(items)} title{'s' if len(items) != 1 else ''}; asking it to analyze them",
                      level="warning")
    await fixes.tell_plex(items, job.id if job else None)
    return len(items)


def _langs_col(subtitles, sidecars):
    langs = subtitle_languages(subtitles, sidecars)
    return "," + ",".join(langs) + "," if langs else ","


async def scan(job: jobs.Job, *, item_ids=None, mode="pending", retry_missing=False):
    """mode: pending | verify | force (see module docstring)."""
    mappings = await db.get_setting("path_mappings")
    if not mappings and not item_ids:
        from . import pathdetect
        await job.message("Looking for your media under /media")
        found = await pathdetect.detect()
        if found["mappings"]:
            mappings = found["mappings"]
            retry_missing = True
            await db.set_setting("path_mappings", mappings)
            events.publish("settings", {})
            await job.log("curatarr", "Detected path mapping automatically: " + ", ".join(
                f"{m['from']} → {m['to']}" for m in mappings)
                + f" ({found['resolved']} of {found['checked']} sampled files found)", level="success")
    workers = max(1, int(await db.get_setting("scan_workers") or 2))
    where, params = [], []
    if item_ids:
        where.append(f"item_id IN ({','.join('?' * len(item_ids))})")
        params += list(item_ids)
    if mode == "pending":
        states = ["probe_status IS NULL", "(plex_size IS NOT NULL AND size IS NOT NULL AND plex_size<>size)"]
        if retry_missing:
            states.append("probe_status='missing'")
        where.append("(" + " OR ".join(states) + ")")
    rows = await db.fetchall(f"SELECT * FROM media_file WHERE {' AND '.join(where) or '1'}", tuple(params))
    force = mode == "force"
    if not rows:
        await job.set_total(0)
        return "Nothing new to read"
    from_plex = 0
    if mode == "pending":
        # Plex has usually analysed the file already: take its track info and leave the disks alone.
        from . import plexmedia
        await job.message("Reading media info from Plex")
        filled = await plexmedia.fill(rows)
        from_plex = len(filled)
        rows = [r for r in rows if r["id"] not in filled]
        if from_plex:
            await job.log("plex", f"Media info for {from_plex} files read from Plex (no disk access)", level="success")
    await job.set_total(len(rows))
    if not rows:
        events.library_changed()
        return f"{from_plex} files read from Plex"
    counts = {"probed": 0, "unchanged": 0, "missing": 0, "error": 0}
    last_flush = time.monotonic()
    queue: asyncio.Queue = asyncio.Queue()
    for r in rows:
        queue.put_nowait(r)

    async def worker():
        while True:
            try:
                r = queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            result = await probe_file(r, mappings, force=force, job_id=job.id)
            counts[result] += 1
            await job.advance(message=Path(r["plex_path"]).name)
            await flush()

    async def flush(final=False):
        # Commit and tell the UI in batches: one refresh every few seconds, not one per file.
        nonlocal last_flush
        if final or time.monotonic() - last_flush > 3:
            last_flush = time.monotonic()
            await db.commit()
            events.library_changed()

    try:
        await asyncio.gather(*(worker() for _ in range(workers)))
    finally:
        await flush(final=True)
    summary = (f"{'Verify' if mode == 'verify' else 'Full read' if force else 'Scan'} finished: {counts['probed']} read with ffprobe, {counts['unchanged']} unchanged, "
               f"{counts['missing']} not reachable, {counts['error']} failed")
    await job.log("ffprobe", summary, level="warning" if counts["missing"] or counts["error"] else "success")
    await tell_plex_about_stale(job)
    if counts["missing"] > len(rows) // 2 and not item_ids:
        await job.log("curatarr", "Some files are not reachable inside the container. Add a path mapping under "
                      "Settings → Library so Plex paths point at your /media mount.", level="warning")
    events.library_changed()
    return summary


async def recheck_hardlinks(job: jobs.Job):
    """Only files known to be hard linked are checked, so this wakes as few disks as possible."""
    rows = await db.fetchall("SELECT id, item_id, local_path, nlink FROM media_file WHERE nlink > 1 AND local_path IS NOT NULL")
    await job.set_total(len(rows))
    freed = 0
    for r in rows:
        try:
            n = os.stat(r["local_path"]).st_nlink
        except OSError:
            n = None
        if n != r["nlink"]:
            await db.execute_nocommit("UPDATE media_file SET nlink=? WHERE id=?", (n, r["id"]))
            if n == 1:
                freed += 1
        await job.advance()
    await db.commit()
    events.library_changed()
    msg = f"Hard links checked: {freed} of {len(rows)} files are no longer shared with the torrent client"
    await job.log("curatarr", msg, level="success")
    return msg


async def verify_batch(job: jobs.Job):
    """Check a batch of files against the disk, oldest-verified first, so the whole library gets
    verified over time without waking every disk at once. Unchanged, already verified files are only stat'ed."""
    size = int(await db.get_setting("verify_batch_size") or 300)
    mappings = await db.get_setting("path_mappings")
    rows = await db.fetchall("SELECT * FROM media_file WHERE probe_status='ok' "
                             "ORDER BY verified_at IS NOT NULL, verified_at ASC, id LIMIT ?", (size,))
    await job.set_total(len(rows))
    counts = {"probed": 0, "unchanged": 0, "missing": 0, "error": 0}
    for r in rows:
        counts[await probe_file(r, mappings, job_id=job.id)] += 1
        if counts["probed"] % 20 == 0:
            await db.commit()
        await job.advance(message=Path(r["plex_path"]).name)
    await db.commit()
    stale = await tell_plex_about_stale(job)
    left = (await db.fetchone("SELECT count(*) AS n FROM media_file WHERE probe_status='ok' AND verified_at IS NULL"))["n"]
    events.library_changed()
    msg = (f"Verified {len(rows)} files: {counts['probed']} read, {counts['unchanged']} unchanged"
           + (f", Plex was outdated for {stale}" if stale else "") + f"; {left} never verified yet")
    await job.log("ffprobe", msg, level="success")
    return msg
