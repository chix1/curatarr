"""Smaller files: re-encode the picture to AV1 where it saves real space without visible loss.

The deciding and the encoding are done by ab-av1 (github.com/alexheretic/ab-av1), an established tool
built for exactly this, which drives ffmpeg, SVT-AV1 and VMAF:
- `ab-av1 crf-search` encodes short samples from across the film at different CRFs and measures each
  with VMAF against the original, and finds the highest CRF (smallest file) that still reaches the
  minimum VMAF (95, ab-av1's own default) within the maximum size. It also predicts the final size and
  how long the encode takes.
- `ab-av1 encode` encodes the whole file at that CRF. Only the picture is encoded; audio and subtitle
  streams are copied, and Curatarr adds attachments (fonts) to the copy.

What Curatarr does around it: picks candidates, runs it in the night window (or now, when you press
"Test now" / "Shrink now"), checks the new file before swapping it in (same length, same streams, really
smaller), keeps the original beside it for Undo, and tells Radarr/Sonarr and Plex.

HDR10 is kept: ffmpeg passes the BT.2020/PQ signalling, the mastering display and the light levels
into the AV1 stream and the MKV header (verified with ab-av1 0.12.0 and ffmpeg 8.1). Never touched:
Dolby Vision and HDR10+ (their dynamic metadata wouldn't survive), HLG (not verified); files still
shared with a torrent; titles locked as final (unless allowed). Without VMAF in ffmpeg (ab-av1 needs it)
nothing is shrunk: there is no fallback measure.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import db, events

SCHEMA = """
CREATE TABLE IF NOT EXISTS shrink_state (
    file_id     INTEGER PRIMARY KEY,
    item_id     INTEGER NOT NULL,
    status      TEXT NOT NULL,       -- tested | approved | encoding | done | failed | unsuitable | undone
    version     TEXT,                -- size:mtime of the file it applies to
    crf         INTEGER,
    quality     TEXT,                -- JSON: metric, mean, worst
    old_size    INTEGER,
    new_size    INTEGER,             -- estimated until done
    fps         REAL,                -- encode speed measured on the samples
    note        TEXT,
    orig_path   TEXT,                -- the kept original while it's kept
    updated_at  TEXT
);
CREATE TABLE IF NOT EXISTS shrink_pref (
    item_id     INTEGER NOT NULL,
    season      INTEGER NOT NULL DEFAULT -1,
    mode        TEXT NOT NULL,       -- 'on' | 'off'
    PRIMARY KEY (item_id, season)
);
"""
DEFAULTS = {"enabled": False, "auto": False, "preset": 6, "min_saving_pct": 25, "vmaf": 95.0,
            "tests_per_night": 10, "keep_days": 7, "include_locked": False, "smaller_releases": False}
MODERN = {"av1"}
MIN_BPP = {"h264": 0.06, "hevc": 0.045, "mpeg2video": 0.0, "vc1": 0.0, "mpeg4": 0.0, "vp9": 0.05}
SAMPLE_S = 20


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


async def settings() -> dict:
    return {**DEFAULTS, **(await db.get_setting("shrink") or {})}


def _prio() -> list[str]:
    return (["ionice", "-c", "3"] if shutil.which("ionice") else []) + ["nice", "-n", "19"]


async def _run(args: list[str], timeout: float | None = None) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(*_prio(), *args, stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return -1, "timed out"
    except asyncio.CancelledError:
        proc.kill()
        await proc.wait()
        raise
    return proc.returncode, (err or b"").decode(errors="replace") + (out or b"").decode(errors="replace")


_vmaf: bool | None = None


async def _has_vmaf() -> bool:
    global _vmaf
    if _vmaf is None:
        code, out = await _run(["ffmpeg", "-hide_banner", "-filters"], 30)
        _vmaf = code == 0 and re.search(r"\blibvmaf\b", out) is not None
    return _vmaf


def _version(f: dict) -> str:
    return f"{f.get('size')}:{int(f.get('mtime') or 0)}"


def _hdr_kind(v: dict) -> str | None:
    """'dv' / 'hdr10plus' (not encoded), 'hdr10', 'hlg' or None for SDR."""
    deep = v.get("deep") or {}
    if v.get("dv_profile") is not None or deep.get("dv_rpu"):
        return "dv"
    if deep.get("hdr10plus") or (deep.get("hdr10plus_tool") or {}).get("present"):
        return "hdr10plus"
    t = v.get("color_transfer") or deep.get("transfer")
    if t == "smpte2084" or deep.get("mastering"):
        return "hdr10"
    if t == "arib-std-b67":
        return "hlg"
    return None


async def _prefs() -> dict:
    return {(r["item_id"], r["season"]): r["mode"] for r in await db.fetchall("SELECT * FROM shrink_pref")}


async def set_pref(item_id: int, mode: str | None, season: int | None = None):
    s = -1 if season is None else int(season)
    if mode in ("on", "off"):
        await db.execute("INSERT INTO shrink_pref (item_id, season, mode) VALUES (?,?,?) ON CONFLICT(item_id, season) "
                         "DO UPDATE SET mode=excluded.mode", (item_id, s, mode))
    else:
        await db.execute("DELETE FROM shrink_pref WHERE item_id=? AND season=?", (item_id, s))
    if mode == "off":
        from . import inbox
        ids = [item_id] + [r["id"] for r in await db.fetchall(
            "SELECT id FROM item WHERE parent_id=?" + ("" if season is None else " AND season=?"),
            (item_id,) if season is None else (item_id, s))]
        for i in ids:
            await inbox.drop_finding(i, "size:shrink")


def _mode(pref: dict, it: dict) -> str | None:
    if it["kind"] == "episode":
        return pref.get((it["parent_id"], it["season"])) or pref.get((it["parent_id"], -1))
    return pref.get((it["id"], -1))


async def candidates(cfg: dict) -> list[dict]:
    """Files worth testing, biggest saving first."""
    from . import checks, locks
    locked = await locks.locked_set()
    pref = await _prefs()
    state = {r["file_id"]: r for r in await db.fetchall("SELECT * FROM shrink_state")}
    rows = await db.fetchall("SELECT mf.*, i.kind, i.parent_id, i.season, i.id AS iid FROM media_file mf JOIN item i ON i.id=mf.item_id "
                             "WHERE mf.probe_status='ok' AND i.kind IN ('movie','episode')")
    out = []
    for f in rows:
        it = {"id": f["iid"], "kind": f["kind"], "parent_id": f["parent_id"], "season": f["season"]}
        mode = _mode(pref, it)
        if mode == "off" or (mode != "on" and not cfg["enabled"]):
            continue
        if f["iid"] in locked and not cfg["include_locked"]:
            continue
        if not (f.get("local_path") or "").lower().endswith(".mkv") or (f.get("nlink") or 1) > 1:
            continue
        st = state.get(f["id"])
        if st and (st["status"] == "undone" or st["version"] == _version(f)):
            continue                          # tested, done or unsuitable for this version – or you undid it
        v = json.loads(f["video"] or "{}")
        codec = v.get("codec")
        if not codec or codec in MODERN or _hdr_kind(v) not in (None, "hdr10"):
            continue                          # DV / HDR10+ wouldn't survive; HLG isn't verified
        bpp = checks.bits_per_pixel(f, v, json.loads(f["audio"] or "[]"))
        if bpp is None or bpp < MIN_BPP.get(codec, 0.06):
            continue
        dur = float(f.get("duration") or 0)
        if dur < 300:
            continue
        out.append({**f, "_video": v, "_bpp": bpp, "_gbh": (f["size"] or 0) / 1e9 / (dur / 3600)})
    out.sort(key=lambda f: -f["_gbh"])
    return out


def ab_av1() -> str | None:
    return shutil.which("ab-av1", path=os.environ.get("CURATARR_BIN", "") + os.pathsep + os.environ.get("PATH", ""))


async def ready() -> tuple[bool, str]:
    """(usable, why not): ab-av1 present and ffmpeg built with VMAF."""
    if not ab_av1():
        return False, "ab-av1 isn't installed in this container"
    if not await _has_vmaf():
        return False, "ffmpeg in this container has no VMAF (libvmaf), which ab-av1 needs; nothing is shrunk"
    return True, ""


async def test(f: dict, cfg: dict, tmpdir: Path, job=None) -> dict:
    """ab-av1 crf-search: {ok, crf, quality, new_size, seconds, note}."""
    args = [ab_av1(), "crf-search", "-i", f["local_path"], "--preset", str(int(cfg["preset"])), "--pix-format", "yuv420p10le",
            "--min-vmaf", str(float(cfg["vmaf"])), "--max-encoded-percent", str(100 - int(cfg["min_saving_pct"])),
            "--temp-dir", str(tmpdir), "--cache", "false", "--stdout-format", "json"]
    code, out = await _run(args, 6 * 3600)
    done = fail = None
    last = None
    for line in out.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if msg.get("type") == "crf-search-done":
            done = msg
        elif msg.get("type") == "crf-search-error":
            fail = msg
        elif msg.get("type") == "sample-encode-done":
            last = msg
    if done and code == 0:
        return {"ok": True, "crf": done["crf"], "quality": {"metric": "VMAF", "mean": round(done.get("vmaf") or 0, 2), "bar": cfg["vmaf"]},
                "new_size": int(done["predicted_encode_size"]), "seconds": done.get("predicted_encode_seconds"),
                "percent": done.get("predicted_encode_percent")}
    if fail:
        best = f" (best try: VMAF {last['vmaf']:.1f} at {last['predicted_encode_percent']:.0f} % of the size)" if last and last.get("vmaf") else ""
        return {"ok": False, "note": f"ab-av1 found no setting with VMAF ≥ {cfg['vmaf']:g} and at least {cfg['min_saving_pct']} % smaller{best}",
                "quality": {"metric": "VMAF", "mean": round(last.get("vmaf") or 0, 2), "bar": cfg["vmaf"]} if last else None}
    tail = [l for l in out.splitlines() if l.strip()][-3:]
    return {"ok": False, "note": "ab-av1 failed: " + " / ".join(tail)[-300:]}


def _fps(v: dict) -> float:
    try:
        a, b = str(v.get("fps") or "24/1").split("/")
        return float(a) / float(b or 1)
    except (ValueError, ZeroDivisionError):
        return 24.0


async def _save(f: dict, status: str, **kw):
    cols = {"item_id": f["item_id"], "status": status, "version": _version(f), "updated_at": _now(), **kw}
    keys = ",".join(cols)
    await db.execute(f"INSERT INTO shrink_state (file_id,{keys}) VALUES (?{',?' * len(cols)}) ON CONFLICT(file_id) DO UPDATE SET "
                     + ",".join(f"{k}=excluded.{k}" for k in cols), (f["id"], *cols.values()))


async def _propose(f: dict, res: dict):
    from . import inbox
    gb = lambda b: f"{b / 1e9:.1f} GB"
    saved = (f["size"] or 0) - res["new_size"]
    q = res["quality"]
    await inbox.put_finding(f["item_id"], {
        "code": "size:shrink", "group": "size", "severity": "info",
        "label": f"Can be {gb(saved)} smaller ({gb(f['size'])} → about {gb(res['new_size'])})",
        "detail": f"{Path(f['plex_path']).name}: ab-av1 found CRF {res['crf']:g} keeps VMAF {q['mean']} (minimum {q['bar']:g}) on its "
                  f"samples. Only the picture is re-encoded; audio, subtitles and fonts are copied as they are.",
        "actions": [{"label": "Shrink tonight", "post": f"/shrink/{f['id']}/approve"},
                    {"label": "Shrink now", "post": f"/shrink/{f['id']}/now"},
                    {"label": "Not this one", "post": f"/items/{f['item_id']}/shrink", "body": {"mode": "off"}}]})


def _window_left(cfg_curate: dict) -> float:
    """Seconds until the night window closes (0 outside it)."""
    from .curate import in_window
    if not in_window(cfg_curate):
        return 0
    now = datetime.now().astimezone()
    h, m = (int(x) for x in cfg_curate["window_end"].split(":"))
    end = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if end <= now:
        end += timedelta(days=1)
    return (end - now).total_seconds()


async def encode(f: dict, job=None) -> str:
    """The whole file, put in place only after checks. Returns a short result."""
    from . import locks, scanner
    cfg = await settings()
    if await locks.is_locked(f["item_id"]) and not cfg["include_locked"]:
        raise ValueError("Locked as final")
    path = Path(f["local_path"])
    st = os.stat(path)
    if st.st_nlink > 1:
        raise ValueError("Still shared with a torrent")
    if shutil.disk_usage(path.parent).free < st.st_size + 5 * 1024 ** 3:
        raise RuntimeError("not enough free space next to the file")
    v = json.loads(f["video"] or "{}")
    state = await db.fetchone("SELECT * FROM shrink_state WHERE file_id=?", (f["id"],))
    crf = (state or {}).get("crf")
    if _hdr_kind(v) not in (None, "hdr10"):
        raise ValueError("Dolby Vision, HDR10+ and HLG files aren't shrunk")
    ok, why = await ready()
    if not ok:
        raise RuntimeError(why)
    if not crf:
        raise ValueError("Test it first")
    tmp = path.with_name(f".{path.stem}.curatarr-av1.mkv")
    await _save(f, "encoding", crf=crf, old_size=st.st_size)
    if job:
        await job.message(f"{path.name}: ab-av1 encodes the picture to AV1 (CRF {crf:g})")
    # Same encoder settings ab-av1 used for the samples; attachments (fonts) copied along with audio and subtitles.
    code, err = await _run([ab_av1(), "encode", "-i", str(path), "-o", str(tmp), "--crf", str(crf), "--preset", str(int(cfg["preset"])),
                            "--pix-format", "yuv420p10le", "--enc", "c:t=copy"])
    try:
        if code != 0:
            raise RuntimeError("ab-av1: " + (err.strip()[-300:] or "encode failed"))
        a = await scanner.ffprobe(str(path))
        b = await scanner.ffprobe(str(tmp))
        da, db_ = float(a["format"]["duration"]), float(b["format"]["duration"])
        if abs(da - db_) > 1.0:
            raise RuntimeError(f"length differs ({da:.1f} s vs {db_:.1f} s)")
        if len(a.get("streams", [])) != len(b.get("streams", [])):
            raise RuntimeError("the stream count differs")
        new = tmp.stat().st_size
        if new > st.st_size * (1 - cfg["min_saving_pct"] / 200):
            raise RuntimeError(f"hardly smaller ({new / 1e9:.1f} GB of {st.st_size / 1e9:.1f} GB)")
        if os.stat(path).st_mtime != st.st_mtime:
            raise RuntimeError("the original changed while encoding")
        orig = path.with_name(path.name + ".curatarr-orig")
        os.replace(path, orig)
        os.replace(tmp, path)
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        await _save(f, "failed", note=str(exc)[:300])
        raise
    await _save(f, "done", old_size=st.st_size, new_size=new, orig_path=str(orig), note=None)
    from . import inbox
    await inbox.drop_finding(f["item_id"], "size:shrink")
    row = await db.fetchone("SELECT * FROM media_file WHERE id=?", (f["id"],))
    await scanner.probe_file(row, await db.get_setting("path_mappings"), force=True, job_id=getattr(job, "id", None))
    await db.commit()
    await _after(f["item_id"], getattr(job, "id", None))
    msg = f"{path.name}: {st.st_size / 1e9:.1f} GB → {new / 1e9:.1f} GB (AV1); the original is kept {cfg['keep_days']} days"
    await events.log("ffmpeg", msg, level="success", item_id=f["item_id"], job_id=getattr(job, "id", None))
    return msg


async def _after(item_id: int, job_id=None):
    """Radarr/Sonarr read the file again (new codec and size); Plex is told."""
    from . import fixes
    from .replace import _context
    try:
        item, show, conn, client = await _context(item_id)
        name = "RefreshMovie" if conn["kind"] == "radarr" else "RefreshSeries"
        key = "movieIds" if conn["kind"] == "radarr" else "seriesId"
        await client.request("POST", "/api/v3/command", json={"name": name, key: [show["arr_id"]] if key == "movieIds" else show["arr_id"]},
                             log=True, item_id=item_id, job_id=job_id, describe=f"{conn['kind'].capitalize()}: rescan after shrinking")
    except Exception as exc:  # not in Radarr/Sonarr, or it's away: Plex still gets told
        await events.log("curatarr", f"Radarr/Sonarr couldn't be asked to rescan: {exc}", level="warning", item_id=item_id)
    await fixes.tell_plex({item_id}, job_id)


async def undo(file_id: int) -> str:
    st = await db.fetchone("SELECT * FROM shrink_state WHERE file_id=?", (file_id,))
    f = await db.fetchone("SELECT * FROM media_file WHERE id=?", (file_id,))
    if not st or st["status"] != "done" or not st["orig_path"] or not Path(st["orig_path"]).exists():
        raise LookupError("The original isn't kept any more")
    os.replace(st["orig_path"], f["local_path"])
    await db.execute("UPDATE shrink_state SET status='undone', orig_path=NULL, updated_at=? WHERE file_id=?", (_now(), file_id))
    from . import scanner
    await scanner.probe_file(f, await db.get_setting("path_mappings"), force=True)
    await db.commit()
    await _after(f["item_id"])
    await events.log("curatarr", f"{Path(f['plex_path']).name}: the original is back", level="success", item_id=f["item_id"])
    return "restored"


async def purge_originals(cfg: dict) -> int:
    """Kept originals older than keep_days are deleted."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=int(cfg["keep_days"]))).isoformat(timespec="seconds")
    n = 0
    for r in await db.fetchall("SELECT * FROM shrink_state WHERE status='done' AND orig_path IS NOT NULL AND updated_at < ?", (cutoff,)):
        try:
            Path(r["orig_path"]).unlink(missing_ok=True)
            n += 1
        except OSError:
            continue
        await db.execute("UPDATE shrink_state SET orig_path=NULL WHERE file_id=?", (r["file_id"],))
    return n


async def run(job, cfg_curate: dict) -> str | None:
    """Night work: delete expired originals, test candidates, encode what's approved while time is left."""
    import tempfile
    cfg = await settings()
    purged = await purge_originals(cfg)
    pref = await _prefs()
    if not cfg["enabled"] and "on" not in pref.values() and not await db.fetchone("SELECT 1 FROM shrink_state WHERE status='approved'"):
        return f"removed {purged} kept originals" if purged else None
    ok, why = await ready()
    if not ok:
        return f"Smaller files: off – {why}"
    tested = proposed = encoded = 0
    since = (datetime.now(timezone.utc) - timedelta(hours=12)).isoformat(timespec="seconds")
    used = (await db.fetchone("SELECT count(*) AS n FROM shrink_state WHERE updated_at>=? AND status IN ('tested','unsuitable','approved')",
                              (since,)))["n"]
    with tempfile.TemporaryDirectory(prefix="curatarr-shrink-") as td:
        for f in (await candidates(cfg))[:max(0, int(cfg["tests_per_night"]) - used)]:
            if _window_left(cfg_curate) < 600:
                break
            try:
                st = os.stat(f["local_path"])
            except OSError:
                continue
            if st.st_size != f["size"] or int(st.st_mtime) != int(f["mtime"] or 0):
                # What Curatarr read about the file is out of date: read it again first, test it next night.
                from . import scanner
                await scanner.probe_file(f, await db.get_setting("path_mappings"), force=True, job_id=getattr(job, "id", None))
                await db.commit()
                continue
            if job:
                await job.checkpoint()
                await job.message(f"{Path(f['plex_path']).name}: ab-av1 searches the best CRF on samples")
            res = await test(f, cfg, Path(td), job)
            tested += 1
            if not res["ok"] or (f["size"] or 1) - res["new_size"] < (f["size"] or 0) * cfg["min_saving_pct"] / 100:
                note = res.get("note") or f"would save less than {cfg['min_saving_pct']} %"
                await _save(f, "unsuitable", note=note, crf=res.get("crf"), quality=json.dumps(res.get("quality")))
                continue
            status = "approved" if cfg["auto"] else "tested"
            await _save(f, status, crf=res["crf"], quality=json.dumps(res["quality"]), old_size=f["size"], new_size=res["new_size"],
                        fps=res.get("seconds"))
            if status == "tested":
                await _propose(f, res)
                proposed += 1
    for st in await db.fetchall("SELECT * FROM shrink_state WHERE status='approved' ORDER BY updated_at"):
        f = await db.fetchone("SELECT * FROM media_file WHERE id=?", (st["file_id"],))
        if not f or _version(f) != st["version"]:
            await db.execute("UPDATE shrink_state SET status='failed', note='the file changed since the test' WHERE file_id=?", (st["file_id"],))
            continue
        need = float(st["fps"] or 0) * 1.3 + 300 if st["fps"] else float(f["duration"] or 0) * 3   # ab-av1's predicted encode time
        if need > _window_left(cfg_curate):
            break                              # can't finish before the window closes: next night
        if job:
            await job.checkpoint()
        try:
            await encode(f, job)
            encoded += 1
        except Exception as exc:  # the original is untouched; noted on the title
            await events.log("ffmpeg", f"{Path(f['plex_path']).name}: shrinking failed, the original is untouched: {exc}",
                             level="error", item_id=f["item_id"])
    parts = [f"{tested} tested", f"{proposed} proposed" if proposed else "", f"{encoded} shrunk" if encoded else "",
             f"{purged} kept originals removed" if purged else ""]
    return "Smaller files: " + ", ".join(p for p in parts if p)


async def approve(file_id: int) -> dict:
    from . import inbox, locks
    st = await db.fetchone("SELECT * FROM shrink_state WHERE file_id=?", (file_id,))
    if not st or st["status"] not in ("tested", "failed"):
        raise LookupError("Nothing to approve for this file")
    cfg = await settings()
    if await locks.is_locked(st["item_id"]) and not cfg["include_locked"]:
        raise ValueError("Locked as final")
    await db.execute("UPDATE shrink_state SET status='approved', updated_at=? WHERE file_id=?", (_now(), file_id))
    await inbox.put_finding(st["item_id"], {"code": "size:shrink", "group": "size", "severity": "info",
                                            "label": "Shrinks tonight", "detail": "Approved; encoded in the night window",
                                            "actions": [{"label": "Cancel", "post": f"/shrink/{file_id}/cancel"}]})
    return {"ok": True}


async def cancel(file_id: int) -> dict:
    from . import inbox
    st = await db.fetchone("SELECT * FROM shrink_state WHERE file_id=?", (file_id,))
    if st and st["status"] == "approved":
        await db.execute("UPDATE shrink_state SET status='tested', updated_at=? WHERE file_id=?", (_now(), file_id))
        await inbox.drop_finding(st["item_id"], "size:shrink")
    return {"ok": True}


async def overview() -> dict:
    rows = await db.fetchall("SELECT status, count(*) AS n, sum(old_size) AS old, sum(new_size) AS new FROM shrink_state GROUP BY status")
    by = {r["status"]: r for r in rows}
    done = by.get("done") or {}
    ok, why = await ready()
    return {"settings": await settings(), "vmaf": await _has_vmaf(), "ready": ok, "why_not": why or None,
            "counts": {k: v["n"] for k, v in by.items()},
            "saved": (done.get("old") or 0) - (done.get("new") or 0)}


async def for_item(item_id: int) -> dict:
    pref = await _prefs()
    it = await db.fetchone("SELECT * FROM item WHERE id=?", (item_id,))
    files = await db.fetchall("SELECT s.*, mf.plex_path FROM shrink_state s JOIN media_file mf ON mf.id=s.file_id "
                              "WHERE s.item_id=? OR s.item_id IN (SELECT id FROM item WHERE parent_id=?)", (item_id, item_id))
    return {"mode": pref.get((item_id, -1)), "general": (await settings())["enabled"],
            "seasons": sorted({s for (i, s) in pref if i == item_id and s >= 0}),
            "season_modes": {s: m for (i, s), m in pref.items() if i == item_id and s >= 0},
            "kind": it and it["kind"],
            "files": [{"file_id": r["file_id"], "name": Path(r["plex_path"]).name, "status": r["status"], "note": r["note"],
                       "old_size": r["old_size"], "new_size": r["new_size"], "quality": json.loads(r["quality"] or "null"),
                       "can_undo": bool(r["orig_path"])} for r in files]}


async def test_now(job, item_id: int) -> str:
    """"Test now": ab-av1 crf-search on the title's files (all episodes of a series), outside the night window."""
    import tempfile
    from . import locks
    ok, why = await ready()
    if not ok:
        raise RuntimeError(why)
    cfg = await settings()
    rows = await db.fetchall("SELECT mf.* FROM media_file mf JOIN item i ON i.id=mf.item_id WHERE (i.id=? OR i.parent_id=?) "
                             "AND mf.probe_status='ok' ORDER BY i.season, i.episode", (item_id, item_id))
    await job.set_total(len(rows))
    out = {"proposed": 0, "not worth it": 0, "skipped": 0}
    with tempfile.TemporaryDirectory(prefix="curatarr-shrink-") as td:
        for f in rows:
            await job.checkpoint()
            name = Path(f["plex_path"]).name
            v = json.loads(f["video"] or "{}")
            reason = ("locked as final" if await locks.is_locked(f["item_id"]) and not cfg["include_locked"] else
                      "still shared with a torrent" if (f.get("nlink") or 1) > 1 else
                      "not an .mkv" if not (f.get("local_path") or "").lower().endswith(".mkv") else
                      "already AV1" if v.get("codec") in MODERN else
                      "Dolby Vision, HDR10+ or HLG" if _hdr_kind(v) not in (None, "hdr10") else None)
            if reason:
                out["skipped"] += 1
                await job.log("curatarr", f"{name}: skipped, {reason}", item_id=f["item_id"])
                await job.advance(message=name)
                continue
            await job.message(f"{name}: ab-av1 searches the best CRF on samples")
            res = await test(f, cfg, Path(td), job)
            if res["ok"] and (f["size"] or 1) - res["new_size"] >= (f["size"] or 0) * cfg["min_saving_pct"] / 100:
                await _save(f, "tested", crf=res["crf"], quality=json.dumps(res["quality"]), old_size=f["size"],
                            new_size=res["new_size"], fps=res.get("seconds"), note=None)
                await _propose(f, res)
                out["proposed"] += 1
                await job.log("ab-av1", f"{name}: CRF {res['crf']:g}, VMAF {res['quality']['mean']}, "
                              f"{f['size'] / 1e9:.1f} → about {res['new_size'] / 1e9:.1f} GB", level="success", item_id=f["item_id"])
            else:
                await _save(f, "unsuitable", note=res.get("note") or "would save too little", quality=json.dumps(res.get("quality")))
                out["not worth it"] += 1
                await job.log("ab-av1", f"{name}: {res.get('note')}", item_id=f["item_id"])
            await job.advance(message=name)
    return "Test: " + ", ".join(f"{n} {k}" for k, n in out.items() if n)


async def shrink_now(job, file_id: int) -> str:
    """"Shrink now": the tested file encoded right away, outside the night window."""
    f = await db.fetchone("SELECT * FROM media_file WHERE id=?", (file_id,))
    st = await db.fetchone("SELECT * FROM shrink_state WHERE file_id=?", (file_id,))
    if not f or not st or st["status"] not in ("tested", "approved", "failed"):
        raise LookupError("Test it first")
    if _version(f) != st["version"]:
        raise ValueError("The file changed since the test; test it again")
    return await encode(f, job)
