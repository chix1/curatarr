"""Checks of a title's tracks and quality (the vision's §1), run by Curate.

Safe fixes are made on the spot, in the MKV header with mkvpropedit (a few kilobytes written, the
picture and sound untouched, never on a hard-linked file):
- an audio track with no language, when it is the file's only audio track: the original language
  Radarr/Sonarr give the title (a single track is the original in practice; dubs come as extra tracks)
- exactly one default audio track: the first one in the original language, else the first one
- no ordinary subtitle marked default (players would force it on); forced subtitles may stay default

What needs a decision becomes a finding under Fixes:
- audio with no language when there are several tracks, duplicated audio tracks, commentary tracks
- a video codec from before HD (MPEG-2, VC-1, MPEG-4 ASP/Xvid), a picture below HD, or a bitrate
  very low for the resolution and codec (bits per pixel), which point to a release worth replacing

Bits per pixel = video bitrate / (width × height × frames per second). Enthusiast guides put good
H.264 encodes around 0.08–0.15 and HEVC/AV1 at roughly half; far below that, detail is lost.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from . import db, events, languages

OLD_CODECS = {"mpeg2video": "MPEG-2", "vc1": "VC-1", "mpeg4": "MPEG-4 ASP (Xvid/DivX)", "msmpeg4v3": "DivX 3",
              "wmv3": "WMV", "h263": "H.263", "mpeg1video": "MPEG-1"}
LOW_BPP = {"h264": 0.04, "hevc": 0.022, "av1": 0.018, "vp9": 0.022}
COMMENTARY = ("comment", "kommentar", "director's", "directors")


def _fps(v: dict) -> float:
    try:
        a, b = str(v.get("fps") or "24/1").split("/")
        return float(a) / float(b or 1)
    except (ValueError, ZeroDivisionError):
        return 24.0


def bits_per_pixel(f: dict, v: dict, audio: list[dict]) -> float | None:
    w, h = v.get("width") or 0, v.get("height") or 0
    if not (w and h):
        return None
    rate = v.get("bitrate")
    if not rate and f.get("size") and f.get("duration"):
        total = f["size"] * 8 / max(float(f["duration"]), 1)
        rate = total - sum(a.get("bitrate") or 0 for a in audio)
    if not rate:
        return None
    return rate / (w * h * _fps(v))


async def _original_language(item: dict) -> str | None:
    show = item if item["kind"] == "movie" else await db.fetchone("SELECT * FROM item WHERE id=?", (item["parent_id"],))
    meta = json.loads((show or {}).get("arr_meta") or "{}")
    return languages.normalize(meta.get("original_language"))


async def _propedit(path: str, args: list[str]) -> tuple[bool, str]:
    proc = await asyncio.create_subprocess_exec("mkvpropedit", path, *args, stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    out, _ = await proc.communicate()
    return proc.returncode in (0, 1), out.decode(errors="replace").strip()[-300:]


async def check_title(item_id: int, job=None) -> dict:
    """Fix what's safe, record the rest. Returns {"fixed": [...], "findings": [...]}."""
    from . import curate, inbox, scanner
    item = await db.fetchone("SELECT * FROM item WHERE id=?", (item_id,))
    files = await db.fetchall("SELECT * FROM media_file WHERE item_id=? AND probe_status='ok'", (item_id,))
    orig = await _original_language(item) if item else None
    fixed, findings = [], []
    mappings = await db.get_setting("path_mappings")
    for f in files:
        v, audio, subs = json.loads(f["video"] or "{}"), json.loads(f["audio"] or "[]"), json.loads(f["subtitles"] or "[]")
        name = Path(f["plex_path"]).name
        mkv = (f["container"] or "").lower() == "matroska"
        editable = mkv and f.get("local_path") and (f.get("nlink") or 1) <= 1 and Path(f["local_path"]).exists()
        args, did = [], []
        # Audio language
        unknown = [i for i, a in enumerate(audio) if not a.get("language")]
        if unknown and len(audio) == 1 and orig and editable:
            args += ["--edit", "track:a1", "--set", f"language={languages.to_iso2(orig)}"]
            did.append(f"audio language set to {orig.upper()} (the original language)")
            audio[0]["language"] = orig
        elif unknown:
            findings.append({"code": "tracks:audio-und", "group": "picture", "severity": "warning",
                             "label": f"{len(unknown)} audio track{'s' if len(unknown) != 1 else ''} with no language",
                             "detail": f"{name}: " + ", ".join(f"track {i + 1} ({audio[i].get('codec')} {audio[i].get('channels') or '?'} ch"
                                                               + (f", “{audio[i]['title']}”" if audio[i].get("title") else "") + ")" for i in unknown)
                                       + (f". The original language is {orig.upper()}." if orig else ""),
                             "actions": [{"label": "Media info", "to": f"/item/{item_id}?tab=files"}]})
        # Exactly one default audio track
        if audio and editable:
            want = next((i for i, a in enumerate(audio) if orig and a.get("language") == orig
                         and not any(c in (a.get("title") or "").lower() for c in COMMENTARY)), 0)
            defaults = [i for i, a in enumerate(audio) if a.get("default")]
            if defaults != [want]:
                for i in range(len(audio)):
                    args += ["--edit", f"track:a{i + 1}", "--set", f"flag-default={1 if i == want else 0}"]
                did.append(f"audio track {want + 1} made the only default")
        # No ordinary subtitle forced on
        if editable:
            for i, s in enumerate(subs):
                if s.get("default") and not s.get("forced"):
                    args += ["--edit", f"track:s{i + 1}", "--set", "flag-default=0"]
                    did.append(f"subtitle track {i + 1} ({(s.get('language') or '?').upper()}) no longer default")
        if args:
            import os
            st = os.stat(f["local_path"])
            ok, out = await _propedit(f["local_path"], args)
            if ok:
                # Keep the modification time: a header edit isn't a new file, and Curate and Muxarr
                # go by it to tell whether a file has changed (else Muxarr would be sent it again).
                os.utime(f["local_path"], ns=(st.st_atime_ns, st.st_mtime_ns))
            if ok:
                fixed += [f"{name}: {d}" for d in did]
                await events.log("mkvpropedit", f"{name}: " + "; ".join(did), level="success", item_id=item_id,
                                 job_id=getattr(job, "id", None))
                await scanner.probe_file(f, mappings, force=True, job_id=getattr(job, "id", None))
                await db.commit()
            else:
                findings.append({"code": "tracks:edit-failed", "group": "picture", "severity": "warning",
                                 "label": "Track flags couldn't be written", "detail": f"{name}: {out}", "actions": []})
        # Duplicates and commentary
        seen: dict = {}
        for i, a in enumerate(audio):
            key = (a.get("language"), a.get("codec"), a.get("channels"))
            if any(c in (a.get("title") or "").lower() for c in COMMENTARY):
                findings.append({"code": f"tracks:commentary:{i}", "group": "picture", "severity": "info",
                                 "label": "Commentary track", "detail": f"{name}: track {i + 1} “{a.get('title')}”. "
                                 "Muxarr removes it if your profile doesn't keep commentary.", "actions": []})
            elif key in seen:
                findings.append({"code": f"tracks:duplicate:{i}", "group": "picture", "severity": "info",
                                 "label": "Duplicated audio track",
                                 "detail": f"{name}: track {i + 1} is the same as track {seen[key] + 1} "
                                           f"({(a.get('language') or '?').upper()} {a.get('codec')} {a.get('channels')} ch)", "actions": []})
            else:
                seen[key] = i
        # Quality: worth replacing?
        codec, h = v.get("codec"), v.get("height") or 0
        replace = [{"label": "Find a better release", "to": f"/item/{item_id}?tab=replace"}]
        if codec in OLD_CODECS:
            findings.append({"code": "quality:old-codec", "group": "replace", "severity": "warning",
                             "label": f"{OLD_CODECS[codec]} video", "detail": f"{name}: a codec from before HD; a current release is "
                             "usually both better and smaller", "actions": replace})
        elif h and h < 576 and (v.get("width") or 0) < 1000:
            findings.append({"code": "quality:sd", "group": "replace", "severity": "info", "label": f"Standard definition ({h}p)",
                             "detail": f"{name}: worth replacing if an HD release exists", "actions": replace})
        bpp = bits_per_pixel(f, v, audio)
        if bpp is not None and codec in LOW_BPP and bpp < LOW_BPP[codec]:
            findings.append({"code": "quality:low-bitrate", "group": "replace", "severity": "info",
                             "label": "Very low bitrate for the resolution",
                             "detail": f"{name}: {bpp:.3f} bits per pixel for {codec.upper()} at {h}p "
                                       f"(below {LOW_BPP[codec]}); likely blocky or smeared in dark and busy scenes",
                             "actions": replace})
    await inbox.set_findings(item_id, findings, await curate._version(item_id))
    if not any(f["code"].startswith("quality:") for f in findings):
        # A good file now (replaced, say): an old proposal of a better release no longer applies.
        await inbox.drop_finding(item_id, "replace:better")
        await db.execute("DELETE FROM better_check WHERE item_id=?", (item_id,))
    return {"fixed": fixed, "findings": findings}
