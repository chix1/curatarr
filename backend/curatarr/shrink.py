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
CREATE TABLE IF NOT EXISTS shrink_test (
    id          INTEGER PRIMARY KEY,
    file_id     INTEGER NOT NULL,
    version     TEXT,                -- size:mtime of the file it was tested on
    at          TEXT NOT NULL,
    settings    TEXT NOT NULL,       -- JSON: encoder, preset, vmaf, min_saving_pct, accuracy
    ok          INTEGER NOT NULL,
    crf         REAL,
    vmaf        REAL,
    new_size    INTEGER,
    percent     REAL,
    encode_seconds REAL,             -- ab-av1's prediction for the whole file
    test_seconds REAL,
    attempts    TEXT,
    drop_dynamic INTEGER,
    note        TEXT
);
CREATE INDEX IF NOT EXISTS shrink_test_file ON shrink_test(file_id);
CREATE TABLE IF NOT EXISTS shrink_pref (
    item_id     INTEGER NOT NULL,
    season      INTEGER NOT NULL DEFAULT -1,
    mode        TEXT NOT NULL,       -- 'on' | 'off'
    PRIMARY KEY (item_id, season)
);
"""
ENCODERS = {"libsvtav1": "CPU (SVT-AV1)", "av1_qsv": "Intel GPU (Quick Sync)"}
DEFAULTS = {"enabled": False, "auto": False, "encoder": "libsvtav1", "preset": 6, "min_saving_pct": 25, "vmaf": 95.0,
            "tests_per_night": 10, "keep_days": 7, "include_locked": False, "smaller_releases": False}
MODERN = {"av1"}
MIN_BPP = {"h264": 0.06, "hevc": 0.045, "mpeg2video": 0.0, "vc1": 0.0, "mpeg4": 0.0, "vp9": 0.05}
SAMPLE_S = 20


STAT_COLS = {"test_id": "INTEGER", "settings": "TEXT", "drop_dynamic": "INTEGER", "encoder": "TEXT", "attempts": "TEXT", "test_seconds": "REAL", "encode_seconds": "REAL",
             "started_at": "TEXT", "done_at": "TEXT", "before": "TEXT", "after": "TEXT"}


async def migrate(conn):
    """Columns added after the table first shipped."""
    cols = {r[1] for r in await (await conn.execute("PRAGMA table_info(shrink_state)")).fetchall()}
    for c, t in STAT_COLS.items():
        if c not in cols:
            await conn.execute(f"ALTER TABLE shrink_state ADD COLUMN {c} {t}")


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


async def _run_live(args: list[str], on_line, timeout: float | None = None) -> tuple[int, str]:
    """Run at the lowest priority and hand every output line (stdout and stderr) to on_line as it comes,
    so a job can show what ab-av1 / ffmpeg is doing. Returns (exit code, the last 200 lines)."""
    proc = await asyncio.create_subprocess_exec(*_prio(), *args, stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    tail: list[str] = []

    async def pump(stream):
        buf = b""
        while True:
            chunk = await stream.read(4096)
            if not chunk:
                break
            buf += chunk
            parts = re.split(rb"[\r\n]", buf)
            buf = parts.pop()
            for raw in parts:
                line = raw.decode(errors="replace").strip()
                if line:
                    tail.append(line)
                    del tail[:-200]
                    try:
                        await on_line(line)
                    except Exception:  # a display problem must never stop the encode
                        pass
        if buf.strip():
            tail.append(buf.decode(errors="replace").strip())

    try:
        await asyncio.wait_for(asyncio.gather(pump(proc.stdout), pump(proc.stderr), proc.wait()), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return -1, "timed out"
    except asyncio.CancelledError:
        proc.kill()
        await proc.wait()
        raise
    return proc.returncode, "\n".join(tail)


class Progress:
    """One file's share of a job: shows the step and the percentage inside the job's overall bar."""

    def __init__(self, job, index: int = 0, count: int = 1, name: str = ""):
        self.job, self.i, self.n, self.name = job, index, max(count, 1), name

    async def __call__(self, fraction: float, text: str, step: bool = False):
        if not self.job:
            return
        prefix = f"{self.name}: " if self.name else ""
        await self.job.set_progress((self.i + max(0.0, min(fraction, 1.0))) / self.n, prefix + text, step)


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
        if not codec or codec in MODERN or not _hdr_ok(v, cfg):
            continue                          # DV / HDR10+ wouldn't survive; HLG (and HDR10 on the GPU) isn't verified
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


QSV_PRESETS = ("veryslow", "slower", "slow", "medium", "fast", "faster", "veryfast")
ACCURACY = {   # how many samples ab-av1 encodes and measures for each CRF it tries
    "quick": ["--samples", "4", "--sample-duration", "10s"],
    "normal": [],                                   # ab-av1's default: one 20 s sample per 12 minutes
    "thorough": ["--sample-every", "6m"],           # one 20 s sample per 6 minutes
}


def test_settings(cfg: dict, override: dict | None = None) -> dict:
    """The settings one test (and the encode that follows it) uses: the general ones, with any you chose
    in the test panel. Checked here, so a bad value never reaches ab-av1."""
    o = override or {}
    enc = o.get("encoder", cfg.get("encoder", "libsvtav1"))
    if enc not in ENCODERS:
        raise ValueError("Unknown encoder")
    if enc == "av1_qsv":
        preset = o.get("preset") if o.get("preset") in QSV_PRESETS else None      # None: the GPU's own default
    else:
        raw = o.get("preset", cfg.get("preset", 6))
        preset = max(2, min(12, int(raw))) if str(raw).isdigit() else int(cfg.get("preset", 6))
    acc = o.get("accuracy", "normal")
    if acc not in ACCURACY:
        raise ValueError("Unknown accuracy")
    return {"encoder": enc, "preset": preset, "vmaf": max(90.0, min(99.0, float(o.get("vmaf", cfg.get("vmaf", 95))))),
            "min_saving_pct": max(5, min(80, int(o.get("min_saving_pct", cfg.get("min_saving_pct", 25))))), "accuracy": acc}


def _enc_args(cfg: dict) -> list[str]:
    """ab-av1's encoder options. With Quick Sync ab-av1 itself maps the CRF to -global_quality and turns on
    look-ahead; with no preset chosen the GPU's own default is used."""
    if cfg.get("encoder") == "av1_qsv":
        return ["-e", "av1_qsv", *(["--preset", str(cfg["preset"])] if cfg.get("preset") else []), "--pix-format", "yuv420p10le"]
    return ["--preset", str(int(cfg.get("preset") or 6)), "--pix-format", "yuv420p10le"]


def hdr_plan(v: dict, cfg: dict, drop_dynamic: bool = False) -> dict:
    """What shrinking does to the picture's HDR, and whether it may.
    {"ok": may shrink, "why": why not, "choice": a choice you must make first (dropping Dolby Vision /
    HDR10+), "result": what the AV1 file will be ("SDR", "HDR10")}.

    - SDR: fine.
    - HDR10: kept (signalling, mastering display, light levels). Verified with SVT-AV1 (CPU); on the GPU
      only after "Check GPU" has verified it on your GPU.
    - Dolby Vision 7 / 8.1 and HDR10+: their dynamic metadata can't be carried into AV1 with these tools,
      but underneath is a full HDR10 picture. Shrinking keeps that and drops Dolby Vision / HDR10+ – only
      when you choose so for the title.
    - Dolby Vision 5 (no HDR10 underneath), 8.4 and HLG: never.
    """
    kind = _hdr_kind(v)
    gpu = cfg.get("encoder") == "av1_qsv"
    hdr10_ok = not gpu or bool(_gpu_cache.get("hdr10"))
    hdr10_why = None if hdr10_ok else "HDR10 on the GPU isn't verified yet – press “Check again” in the GPU box, or use the CPU"
    if kind is None:
        return {"ok": True, "why": None, "choice": None, "result": "SDR"}
    if kind == "hdr10":
        return {"ok": hdr10_ok, "why": hdr10_why, "choice": None, "result": "HDR10"}
    if kind == "hlg":
        return {"ok": False, "why": "HLG isn't verified with ab-av1, so it isn't shrunk", "choice": None, "result": None}
    if kind == "dv":
        p, compat = v.get("dv_profile"), v.get("dv_compat")
        if p == 5 or compat == 0 or (p == 8 and compat == 4):
            return {"ok": False, "why": f"Dolby Vision profile {p}{'.' + str(compat) if compat is not None else ''} has no HDR10 picture "
                    "underneath; never shrunk", "choice": None, "result": None}
        label = f"Dolby Vision {p}{'.' + str(compat) if compat is not None else ''}"
        if not drop_dynamic:
            return {"ok": False, "why": None, "result": "HDR10",
                    "choice": f"{label}: Dolby Vision can't come along to AV1. The HDR10 picture underneath stays – "
                              "the film plays as HDR10 instead of Dolby Vision."}
        return {"ok": hdr10_ok, "why": hdr10_why, "choice": None, "result": "HDR10 (Dolby Vision dropped)"}
    if kind == "hdr10plus":
        if not drop_dynamic:
            return {"ok": False, "why": None, "result": "HDR10",
                    "choice": "HDR10+: its scene-by-scene metadata can't come along to AV1. The HDR10 picture and its "
                              "static metadata stay – the film plays as HDR10."}
        return {"ok": hdr10_ok, "why": hdr10_why, "choice": None, "result": "HDR10 (HDR10+ dropped)"}
    return {"ok": False, "why": "unknown HDR", "choice": None, "result": None}


def _hdr_ok(v: dict, cfg: dict, drop_dynamic: bool = False) -> bool:
    return hdr_plan(v, cfg, drop_dynamic)["ok"]



CLIP_S = 20


def clip_dir(file_id: int, test_id: int | None = None) -> Path:
    d = Path(os.environ.get("CURATARR_CONFIG", "/config")) / "cache" / "shrink" / str(int(file_id))
    return d / f"t{int(test_id)}" if test_id else d


async def make_clip(f: dict, crf: float, cfg: dict, prog=None, test_id: int | None = None) -> int:
    """Three 20-second stretches (a quarter, half and three quarters in): each as the original (copied, not
    re-encoded) and as ab-av1 encodes it at the CRF the test found – the same frames, to compare in the
    browser. Returns how many were made."""
    d = clip_dir(f["id"], test_id)
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True, exist_ok=True)
    dur = float(f.get("duration") or 0)
    v = json.loads(f.get("video") or "{}")
    tag = ["-tag:v", "hvc1"] if v.get("codec") == "hevc" else []
    made = 0
    for i, at in enumerate((0.25, 0.5, 0.75)):
        if prog:
            await prog(i / 3, f"making comparison clip {i + 1} of 3", step=i == 0)
        start = max(0.0, dur * at - CLIP_S / 2)
        src = d / f"part{i}.mkv"
        code, _ = await _run(["ffmpeg", "-hide_banner", "-v", "error", "-y", "-ss", f"{start:.2f}", "-i", f["local_path"], "-t", str(CLIP_S),
                              "-map", "0:v:0", "-c", "copy", "-an", "-sn", "-dn", str(src)], 300)
        if code != 0:
            continue
        c1, _ = await _run(["ffmpeg", "-hide_banner", "-v", "error", "-y", "-i", str(src), "-c", "copy", *tag, "-movflags", "+faststart",
                            str(d / f"orig{i}.mp4")], 300)
        c2, _ = await _run([ab_av1(), "encode", "-i", str(src), "-o", str(d / f"av1{i}.mp4"), "--crf", str(crf), *_enc_args(cfg),
                            "--video-only"], 1800)
        src.unlink(missing_ok=True)
        if c1 == 0 and c2 == 0:
            (d / f"part{i}.json").write_text(json.dumps({"at": start, "orig": (d / f"orig{i}.mp4").stat().st_size,
                                                         "av1": (d / f"av1{i}.mp4").stat().st_size}))
            made += 1
    return made

async def gpu_check() -> dict:
    """Can Curatarr encode AV1 on an Intel GPU? Step by step, so it's clear where it stops:
    the device is in the container, Curatarr may open it, the Intel driver starts, AV1 encodes."""
    import glob
    steps = []

    def step(label, ok, detail=""):
        steps.append({"label": label, "ok": ok, "detail": detail})
        return ok

    devices = sorted(glob.glob("/dev/dri/renderD*"))
    if not step("GPU device in the container", bool(devices), ", ".join(devices) or
                "none – add the device /dev/dri to the Curatarr container in Unraid (Add another Path, Port, Variable, Label or Device → Device)"):
        return {"ok": False, "steps": steps, "message": steps[-1]["detail"]}
    readable = [d for d in devices if os.access(d, os.R_OK | os.W_OK)]
    if not step("Curatarr may use it", bool(readable), ", ".join(readable) or
                "no permission – restart the container (it joins the device's group at start)"):
        return {"ok": False, "steps": steps, "message": steps[-1]["detail"]}
    code, out = await _run(["ffmpeg", "-hide_banner", "-v", "error", "-init_hw_device", f"vaapi=va:{readable[0]}",
                            "-init_hw_device", "qsv=qs@va", "-f", "lavfi", "-i", "nullsrc=s=64x64", "-t", "0.04", "-f", "null", "-"], 60)
    if not step("Intel driver starts (VA-API and Quick Sync)", code == 0, out.strip()[-300:] if code else "iHD driver, oneVPL runtime"):
        return {"ok": False, "steps": steps, "message": "The Intel driver didn't start: " + steps[-1]["detail"]}
    t0 = time.monotonic()
    code, out = await _run(["ffmpeg", "-hide_banner", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=24",
                            "-t", "5", "-pix_fmt", "p010le", "-c:v", "av1_qsv", "-f", "null", "-"], 120)
    secs = time.monotonic() - t0
    if not step("AV1 encoding on the GPU", code == 0, f"5 s of 1080p in {secs:.1f} s ({120 / max(secs, 0.01):.0f} fps)" if code == 0
                else out.strip()[-300:]):
        return {"ok": False, "steps": steps, "message": "The GPU didn't encode AV1: " + steps[-1]["detail"]}
    av1_detail = steps[-1]["detail"]
    hdr10 = await _gpu_hdr10_check(step)
    return {"ok": True, "hdr10": hdr10, "steps": steps,
            "message": f"Intel GPU encodes AV1 – {av1_detail}" + ("; HDR10 too" if hdr10 else "; HDR10 only on the CPU")}


async def _gpu_hdr10_check(step) -> bool:
    """HDR10 through the GPU: encode a short HDR10 test picture (PQ, BT.2020, mastering display, light
    levels) with av1_qsv and read back what the AV1 file says. PQ must survive; mastering values missing
    from the stream are fine, Curatarr writes them into the MKV header after each encode."""
    import tempfile
    with tempfile.TemporaryDirectory(prefix="curatarr-gpu-") as td:
        src, out = Path(td) / "hdr10.mkv", Path(td) / "av1.mkv"
        code, err = await _run(["ffmpeg", "-hide_banner", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=24", "-t", "2",
                                "-pix_fmt", "yuv420p10le", "-c:v", "libx265", "-preset", "ultrafast", "-x265-params",
                                "colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:hdr10=1:max-cll=1000,400:log-level=error:"
                                "master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1)",
                                "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc", str(src)], 120)
        if code != 0:
            step("HDR10 on the GPU", False, "couldn't make the HDR10 test picture: " + err.strip()[-200:])
            return False
        code, err = await _run(["ffmpeg", "-hide_banner", "-v", "error", "-i", str(src), "-pix_fmt", "p010le", "-c:v", "av1_qsv", str(out)], 120)
        if code != 0:
            step("HDR10 on the GPU", False, "the GPU didn't encode the HDR10 test picture: " + err.strip()[-200:])
            return False
        from . import scanner
        probe = await scanner.ffprobe(str(out))
        vs = next((x for x in probe.get("streams", []) if x.get("codec_type") == "video"), {}) or {}
        have = {sd.get("side_data_type") for sd in vs.get("side_data_list", []) or []}
        pq = vs.get("color_transfer") == "smpte2084" and vs.get("color_primaries") == "bt2020"
        meta = {"Mastering display metadata", "Content light level metadata"} <= have
        step("HDR10 on the GPU", pq, ("PQ/BT.2020 kept" + (", mastering display and light levels kept" if meta else
                                      "; mastering values aren't in the GPU's stream, Curatarr adds them to the MKV header"))
             if pq else f"the AV1 file isn't HDR10 (transfer {vs.get('color_transfer') or 'missing'}): HDR10 stays on the CPU")
        return pq


async def ready() -> tuple[bool, str]:
    """(usable, why not): ab-av1 present and ffmpeg built with VMAF."""
    if not ab_av1():
        return False, "ab-av1 isn't installed in this container"
    if not await _has_vmaf():
        return False, "ffmpeg in this container has no VMAF (libvmaf), which ab-av1 needs; nothing is shrunk"
    return True, ""


async def test(f: dict, cfg: dict, tmpdir: Path, job=None, prog=None) -> dict:
    """ab-av1 crf-search: {ok, crf, quality, new_size, seconds, attempts, note}. Progress: each sample
    encoded and measured, and each CRF tried with its VMAF and size, as ab-av1 reports them."""
    enc = ENCODERS.get(cfg.get("encoder"), "CPU")
    args = [ab_av1(), "crf-search", "-i", f["local_path"], *_enc_args(cfg), *ACCURACY.get(cfg.get("accuracy", "normal"), []),
            "--min-vmaf", str(float(cfg["vmaf"])), "--max-encoded-percent", str(100 - int(cfg["min_saving_pct"])),
            "--temp-dir", str(tmpdir), "--cache", "false", "--stdout-format", "json"]
    state = {"done": None, "fail": None, "last": None, "attempts": []}
    started = time.monotonic()

    async def line(l: str):
        if l.startswith("{"):
            try:
                msg = json.loads(l)
            except ValueError:
                return
            t = msg.get("type")
            if t == "sample-encode-done":
                state["last"] = msg
                state["attempts"].append({"crf": msg.get("crf"), "vmaf": msg.get("vmaf"), "percent": msg.get("predicted_encode_percent")})
            elif t == "crf-search-done":
                state["done"] = msg
            elif t == "crf-search-error":
                state["fail"] = msg
            return
        if not prog:
            return
        n = len(state["attempts"])
        m = re.search(r"encoding sample (\d+)/(\d+) crf ([\d.]+)", l)
        if m:
            await prog(min(0.9, n / 8), f"try {n + 1}: encoding sample {m.group(1)} of {m.group(2)} at CRF {m.group(3)} ({enc})")
            return
        if "ab_av1::vmaf" in l:
            await prog(min(0.9, n / 8 + 0.05), f"try {n + 1}: measuring VMAF against the original")
            return
        m = re.search(r"crf ([\d.]+) VMAF ([\d.]+) \((\d+)%\)", l)
        if m and "crf_search" in l:
            await prog(min(0.9, n / 8), f"try {n}: CRF {m.group(1)} gives VMAF {m.group(2)} at {m.group(3)} % of the size", step=True)

    if prog:
        await prog(0, f"ab-av1 looks for the best setting on samples ({enc})", step=True)
    code, out = await _run_live(args, line, 6 * 3600)
    secs = time.monotonic() - started
    done, fail, last = state["done"], state["fail"], state["last"]
    if done and code == 0:
        return {"ok": True, "crf": done["crf"], "attempts": state["attempts"], "test_seconds": secs,
                "quality": {"metric": "VMAF", "mean": round(done.get("vmaf") or 0, 2), "bar": cfg["vmaf"],
                            "encoder": cfg.get("encoder", "libsvtav1")},
                "new_size": int(done["predicted_encode_size"]), "seconds": done.get("predicted_encode_seconds"),
                "percent": done.get("predicted_encode_percent")}
    if fail:
        best = f" (best try: VMAF {last['vmaf']:.1f} at {last['predicted_encode_percent']:.0f} % of the size)" if last and last.get("vmaf") else ""
        return {"ok": False, "attempts": state["attempts"], "test_seconds": secs,
                "note": f"ab-av1 found no setting with VMAF ≥ {cfg['vmaf']:g} and at least {cfg['min_saving_pct']} % smaller{best}",
                "quality": {"metric": "VMAF", "mean": round(last.get("vmaf") or 0, 2), "bar": cfg["vmaf"]} if last else None}
    tail = [l for l in out.splitlines() if l.strip()][-3:]
    return {"ok": False, "attempts": state["attempts"], "note": "ab-av1 failed: " + " / ".join(tail)[-300:]}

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
        "detail": f"{Path(f['plex_path']).name}: ab-av1 found CRF {res['crf']:g} keeps VMAF {q['mean']} (minimum {q['bar']:g}, "
                  f"{ENCODERS.get(q.get('encoder'), 'CPU')}) on its "
                  f"samples. Only the picture is re-encoded; audio, subtitles and fonts are copied as they are.",
        "actions": [{"label": "Compare and figures", "to": f"/item/{f['item_id']}?tab=av1"},
                    {"label": "Shrink tonight", "post": f"/shrink/{f['id']}/approve"},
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


async def _keep_hdr10(tmp: Path, v: dict, probe: dict, prog=None):
    """An HDR source must come out HDR10: PQ in the AV1 stream, else the file is thrown away. Mastering
    display and light levels missing from the stream go into the MKV header (mkvpropedit), from the source."""
    from . import fixes
    vs = next((x for x in probe.get("streams", []) if x.get("codec_type") == "video"), {}) or {}
    if vs.get("color_transfer") != "smpte2084":
        raise RuntimeError(f"the new file isn't HDR10 (colour transfer {vs.get('color_transfer') or 'missing'}); the original stays")
    have = {sd.get("side_data_type") for sd in vs.get("side_data_list", []) or []}
    deep = v.get("deep") or {}
    if (deep.get("mastering") or deep.get("light")) and not ({"Mastering display metadata", "Content light level metadata"} <= have):
        if prog:
            await prog(0.955, "writing the HDR10 mastering values into the MKV header", step=True)
        await fixes._mkvpropedit(str(tmp), {**fixes.HDR10, "mastering": deep.get("mastering"), "light": deep.get("light")})


def _snapshot(size: int, probe: dict) -> dict:
    """Size, picture and bitrate of a file, for the before/after figures."""
    v = next((x for x in probe.get("streams", []) if x.get("codec_type") == "video"), {}) or {}
    dur = float((probe.get("format") or {}).get("duration") or 0)
    audio = sum(int(x.get("bit_rate") or (x.get("tags") or {}).get("BPS") or 0) for x in probe.get("streams", [])
                if x.get("codec_type") == "audio")
    total = size * 8 / dur if dur else 0
    return {"size": size, "codec": v.get("codec_name"), "width": v.get("width"), "height": v.get("height"),
            "pix_fmt": v.get("pix_fmt"), "duration": dur, "bitrate": int(total), "video_bitrate": int(max(total - audio, 0)),
            "gb_per_hour": round(size / 1e9 / (dur / 3600), 2) if dur else None}


async def encode(f: dict, job=None, prog=None) -> str:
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
    # The settings of the test that found this CRF: same encoder and preset, or the CRF wouldn't mean the same.
    tset = json.loads(state["settings"]) if state and state.get("settings") else test_settings(cfg, {"encoder": (state or {}).get("encoder") or cfg["encoder"]})
    if tset["encoder"] == "av1_qsv":
        await gpu_status()
    plan = hdr_plan(v, tset, bool((state or {}).get("drop_dynamic")))
    if not plan["ok"]:
        raise ValueError(plan["why"] or "Dolby Vision / HDR10+: test it with “without Dolby Vision / HDR10+” first")
    ok, why = await ready()
    if not ok:
        raise RuntimeError(why)
    if not crf:
        raise ValueError("Test it first")
    tmp = path.with_name(f".{path.stem}.curatarr-av1.mkv")
    enc = ENCODERS.get(tset["encoder"], "CPU")
    started_at, t0 = _now(), time.monotonic()
    await _save(f, "encoding", crf=crf, old_size=st.st_size, encoder=tset["encoder"], started_at=started_at)
    prog = prog or Progress(job, name=path.name)
    await prog(0, f"encoding the picture to AV1 at CRF {crf:g} ({enc})", step=True)

    async def line(l: str):
        m = re.search(r"(\d+)%, ([\d.]+) fps, eta (.+)$", l)
        if m:
            await prog(int(m.group(1)) / 100 * 0.94, f"encoding: {m.group(1)} % · {m.group(2)} fps · about {m.group(3)} left ({enc})")

    # Same encoder settings ab-av1 used for the samples; attachments (fonts) copied along with audio and subtitles.
    code, err = await _run_live([ab_av1(), "encode", "-i", str(path), "-o", str(tmp), "--crf", str(crf), *_enc_args(tset),
                                 "--enc", "c:t=copy"], line)
    enc_secs = time.monotonic() - t0
    try:
        if code != 0:
            raise RuntimeError("ab-av1: " + (err.strip()[-300:] or "encode failed"))
        await prog(0.95, "checking the new file: length, streams, size", step=True)
        a = await scanner.ffprobe(str(path))
        b = await scanner.ffprobe(str(tmp))
        da, db_ = float(a["format"]["duration"]), float(b["format"]["duration"])
        if abs(da - db_) > 1.0:
            raise RuntimeError(f"length differs ({da:.1f} s vs {db_:.1f} s)")
        if len(a.get("streams", [])) != len(b.get("streams", [])):
            raise RuntimeError("the stream count differs")
        if _hdr_kind(v):
            await _keep_hdr10(tmp, v, b, prog)
            b = await scanner.ffprobe(str(tmp))
        new = tmp.stat().st_size
        if new > st.st_size * (1 - cfg["min_saving_pct"] / 200):
            raise RuntimeError(f"hardly smaller ({new / 1e9:.1f} GB of {st.st_size / 1e9:.1f} GB)")
        if os.stat(path).st_mtime != st.st_mtime:
            raise RuntimeError("the original changed while encoding")
        await prog(0.97, "putting the new file in place; the original is kept beside it", step=True)
        orig = path.with_name(path.name + ".curatarr-orig")
        os.replace(path, orig)
        os.replace(tmp, path)
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        await _save(f, "failed", note=str(exc)[:300], encode_seconds=enc_secs)
        raise
    await _save(f, "done", old_size=st.st_size, new_size=new, orig_path=str(orig), note=None, encode_seconds=enc_secs,
                done_at=_now(), before=json.dumps(_snapshot(st.st_size, a)), after=json.dumps(_snapshot(new, b)))
    await prog(0.98, "telling Radarr/Sonarr and Plex", step=True)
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
    """Night work, taking its turn with any AV1 job started by hand."""
    if job:
        await _turn(job)
    else:
        await _busy.acquire()
    try:
        return await _night(job, cfg_curate)
    finally:
        _busy.release()


async def _night(job, cfg_curate: dict) -> str | None:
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
            tset = test_settings(cfg)
            res = await test(f, {**cfg, **tset}, Path(td), job, Progress(job, name=Path(f["plex_path"]).name))
            tested += 1
            if res["ok"] and (f["size"] or 1) - res["new_size"] < (f["size"] or 0) * cfg["min_saving_pct"] / 100:
                res = {**res, "ok": False, "note": f"would save less than {cfg['min_saving_pct']} %"}
            test_id = await record_test(f, tset, res, False)
            if not res["ok"] or (f["size"] or 1) - res["new_size"] < (f["size"] or 0) * cfg["min_saving_pct"] / 100:
                note = res.get("note") or f"would save less than {cfg['min_saving_pct']} %"
                await _save(f, "unsuitable", note=note, crf=res.get("crf"), quality=json.dumps(res.get("quality")))
                continue
            await make_clip(f, res["crf"], {**cfg, **tset}, None, test_id)
            status = "approved" if cfg["auto"] else "tested"
            await _save(f, status, crf=res["crf"], quality=json.dumps(res["quality"]), old_size=f["size"], new_size=res["new_size"],
                        fps=res.get("seconds"), attempts=json.dumps(res.get("attempts") or []), test_seconds=res.get("test_seconds"),
                        encoder=tset["encoder"], test_id=test_id, settings=json.dumps(tset))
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
            await encode(f, job, Progress(job, name=Path(f["plex_path"]).name))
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


def clips(file_id: int, test_id: int | None = None) -> list[dict]:
    d = clip_dir(file_id, test_id)
    out = []
    for i in range(3):
        meta = d / f"part{i}.json"
        if meta.exists() and (d / f"orig{i}.mp4").exists() and (d / f"av1{i}.mp4").exists():
            out.append({"part": i, **json.loads(meta.read_text())})
    if not out and not test_id and (d / "orig.mp4").exists() and (d / "av1.mp4").exists():      # clips from 0.33
        out.append({"part": -1, "at": None, "orig": (d / "orig.mp4").stat().st_size, "av1": (d / "av1.mp4").stat().st_size})
    return out


async def record_test(f: dict, tset: dict, res: dict, drop: bool) -> int:
    """Keep every test with the settings it used, so tests with different settings can be compared."""
    q = res.get("quality") or {}
    return await db.execute(
        "INSERT INTO shrink_test (file_id, version, at, settings, ok, crf, vmaf, new_size, percent, encode_seconds, test_seconds, "
        "attempts, drop_dynamic, note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (f["id"], _version(f), _now(), json.dumps(tset), int(bool(res.get("ok"))), res.get("crf"), q.get("mean"), res.get("new_size"),
         res.get("percent"), res.get("seconds"), res.get("test_seconds"), json.dumps(res.get("attempts") or []), int(drop), res.get("note")))


async def use_test(test_id: int) -> dict:
    """Make a recorded test the one "Shrink" uses: its CRF, encoder and preset."""
    t = await db.fetchone("SELECT * FROM shrink_test WHERE id=?", (test_id,))
    if not t or not t["ok"]:
        raise LookupError("Only a test that found a setting can be used")
    f = await db.fetchone("SELECT * FROM media_file WHERE id=?", (t["file_id"],))
    if not f or _version(f) != t["version"]:
        raise ValueError("The file changed since this test; test it again")
    st = await db.fetchone("SELECT status FROM shrink_state WHERE file_id=?", (t["file_id"],))
    if st and st["status"] in ("encoding", "done"):
        raise ValueError("Already shrunk or being shrunk")
    tset = json.loads(t["settings"])
    await _save(f, "tested", crf=t["crf"], test_id=t["id"], settings=t["settings"], encoder=tset["encoder"],
                quality=json.dumps({"metric": "VMAF", "mean": t["vmaf"], "bar": tset["vmaf"], "encoder": tset["encoder"]}),
                old_size=f["size"], new_size=t["new_size"], fps=t["encode_seconds"], attempts=t["attempts"],
                test_seconds=t["test_seconds"], drop_dynamic=t["drop_dynamic"], note=None)
    return {"ok": True}


async def for_item(item_id: int) -> dict:
    """Everything the AV1 page shows for a movie, a series (all seasons) or an episode."""
    from . import checks, locks
    cfg = await settings()
    pref = await _prefs()
    locked = await locks.locked_set()
    it = await db.fetchone("SELECT * FROM item WHERE id=?", (item_id,))
    if not it:
        raise LookupError("No such title")
    rows = await db.fetchall("SELECT mf.*, i.kind, i.parent_id, i.season, i.episode, i.title AS ep_title, i.id AS iid "
                             "FROM media_file mf JOIN item i ON i.id=mf.item_id WHERE (i.id=? OR i.parent_id=?) "
                             "ORDER BY i.season, i.episode, mf.id", (item_id, item_id))
    states = {r["file_id"]: r for r in await db.fetchall(
        f"SELECT * FROM shrink_state WHERE file_id IN ({','.join('?' * len(rows)) or 'NULL'})", [r["id"] for r in rows])}
    tests: dict[int, list] = {}
    for t in await db.fetchall(f"SELECT * FROM shrink_test WHERE file_id IN ({','.join('?' * len(rows)) or 'NULL'}) ORDER BY id DESC",
                               [r["id"] for r in rows]):
        if len(tests.setdefault(t["file_id"], [])) < 12:
            tests[t["file_id"]].append(t)
    files, totals = [], {"files": 0, "size": 0, "tested": 0, "estimate_saving": 0, "done": 0, "saved": 0, "eligible": 0}
    for f in rows:
        v = json.loads(f["video"] or "{}")
        audio = json.loads(f["audio"] or "[]")
        bpp = checks.bits_per_pixel(f, v, audio) if v else None
        dur = float(f["duration"] or 0)
        mode = _mode(pref, {"id": f["iid"], "kind": f["kind"], "parent_id": f["parent_id"], "season": f["season"]})
        why = ("not read yet" if f["probe_status"] != "ok" else
               "locked as final" if f["iid"] in locked and not cfg["include_locked"] else
               "still shared with a torrent" if (f.get("nlink") or 1) > 1 else
               "not an .mkv" if not (f.get("local_path") or "").lower().endswith(".mkv") else
               "already AV1" if v.get("codec") in MODERN else None)          # "Never" at night doesn't stop a manual test
        st = states.get(f["id"]) or {}
        plan = hdr_plan(v, cfg, bool(st.get("drop_dynamic"))) if v else {"ok": False, "why": None, "choice": None, "result": None}
        if not why and not plan["ok"] and plan["why"]:
            why = plan["why"]
        stale = bool(st) and st.get("status") not in ("done", "undone") and st.get("version") != _version(f)
        entry = {
            "file_id": f["id"], "item_id": f["iid"], "name": Path(f["plex_path"]).name, "season": f["season"], "episode": f["episode"],
            "episode_title": f["ep_title"] if f["kind"] == "episode" else None,
            "size": f["size"], "duration": dur, "codec": v.get("codec"), "width": v.get("width"), "height": v.get("height"),
            "bits": v.get("bits"), "hdr": _hdr_kind(v), "bpp": round(bpp, 3) if bpp else None,
            "gb_per_hour": round((f["size"] or 0) / 1e9 / (dur / 3600), 2) if dur else None,
            "video_bitrate": int(bpp * (v.get("width") or 0) * (v.get("height") or 0) * _fps(v)) if bpp else None,
            "why_not": why, "hdr_choice": None if why else plan["choice"], "hdr_result": plan["result"],
            "dv_profile": v.get("dv_profile"), "drop_dynamic": bool(st.get("drop_dynamic")),
            "status": None if stale else st.get("status"), "note": st.get("note"),
            "crf": st.get("crf"), "quality": json.loads(st.get("quality") or "null"), "estimate": st.get("new_size"),
            "predicted_seconds": st.get("fps"), "attempts": json.loads(st.get("attempts") or "[]"),
            "test_seconds": st.get("test_seconds"), "encode_seconds": st.get("encode_seconds"), "encoder": st.get("encoder"),
            "before": json.loads(st.get("before") or "null"), "after": json.loads(st.get("after") or "null"),
            "done_at": st.get("done_at"), "can_undo": bool(st.get("orig_path")) and Path(st["orig_path"]).exists(),
            "clips": clips(f["id"], st.get("test_id")) or (clips(f["id"]) if not st.get("test_id") else []),
            "test_id": st.get("test_id"), "settings": json.loads(st.get("settings") or "null"),
            "tests": [{"id": t["id"], "at": t["at"], "settings": json.loads(t["settings"]), "ok": bool(t["ok"]), "crf": t["crf"],
                       "vmaf": t["vmaf"], "new_size": t["new_size"], "percent": t["percent"], "encode_seconds": t["encode_seconds"],
                       "test_seconds": t["test_seconds"], "note": t["note"], "drop_dynamic": bool(t["drop_dynamic"]),
                       "current": t["version"] == _version(f), "clips": clips(f["id"], t["id"])}
                      for t in tests.get(f["id"], [])],
        }
        files.append(entry)
        totals["files"] += 1
        totals["size"] += f["size"] or 0
        totals["eligible"] += 0 if (why or (entry["hdr_choice"] and not entry["drop_dynamic"])) else 1
        if entry["status"] in ("tested", "approved") and entry["estimate"]:
            totals["tested"] += 1
            totals["estimate_saving"] += (f["size"] or 0) - entry["estimate"]
        if entry["status"] == "done" and entry["before"] and entry["after"]:
            totals["done"] += 1
            totals["saved"] += entry["before"]["size"] - entry["after"]["size"]
    seasons = sorted({f["season"] for f in files if f["season"] is not None})
    return {"kind": it["kind"], "title": it["title"], "files": files, "totals": totals, "seasons": seasons,
            "mode": pref.get((item_id, -1)), "season_modes": {s: m for (i, s), m in pref.items() if i == item_id and s >= 0},
            "general": cfg["enabled"], "settings": {k: cfg[k] for k in ("encoder", "vmaf", "min_saving_pct", "preset", "keep_days")},
            "gpu_hdr10": _gpu_cache.get("hdr10"), "qsv_presets": list(QSV_PRESETS),
            "encoders": ENCODERS}


_gpu_cache: dict = {}
_busy = asyncio.Lock()          # one AV1 test or encode at a time; others wait their turn


async def _turn(job):
    if _busy.locked():
        await job.set_progress(0, "waiting for another AV1 job to finish", step=True)
    await _busy.acquire()


async def gpu_status(fresh: bool = False) -> dict:
    """The GPU check, remembered for ten minutes."""
    if fresh or not _gpu_cache or time.monotonic() - _gpu_cache.get("at", 0) > 600:
        _gpu_cache.clear()
        _gpu_cache.update(await gpu_check(), at=time.monotonic())
    return {k: v for k, v in _gpu_cache.items() if k != "at"}


async def test_now(job, item_id: int, season: int | None = None, file_ids: list[int] | None = None,
                   drop_dynamic: bool = False, override: dict | None = None) -> str:
    """"Test": ab-av1 crf-search on the title's files (a series' episodes, or one season's), outside the
    night window, plus comparison clips. Nothing in the library is changed."""
    import tempfile
    from . import locks
    ok, why = await ready()
    if not ok:
        raise RuntimeError(why)
    await _turn(job)
    try:
        return await _test_now(job, item_id, season, file_ids, drop_dynamic, override)
    finally:
        _busy.release()


async def _test_now(job, item_id: int, season, file_ids, drop_dynamic: bool = False, override: dict | None = None) -> str:
    import tempfile
    from . import locks
    general = await settings()
    cfg = {**general, **test_settings(general, override)}      # this test's encoder, preset, VMAF, saving, accuracy
    tset = test_settings(general, override)
    if cfg.get("encoder") == "av1_qsv":
        await gpu_status()
    rows = await db.fetchall("SELECT mf.* FROM media_file mf JOIN item i ON i.id=mf.item_id WHERE (i.id=? OR i.parent_id=?) "
                             "AND mf.probe_status='ok'" + (" AND i.season=?" if season is not None else "") + " ORDER BY i.season, i.episode",
                             (item_id, item_id, season) if season is not None else (item_id, item_id))
    if file_ids:
        rows = [r for r in rows if r["id"] in file_ids]
    await job.set_total(len(rows))
    out = {"proposed": 0, "not worth it": 0, "skipped": 0, "failed": 0}
    with tempfile.TemporaryDirectory(prefix="curatarr-shrink-") as td:
        for i, f in enumerate(rows):
            await job.checkpoint()
            name = Path(f["plex_path"]).name
            prog = Progress(job, i, len(rows), name if len(rows) > 1 else "")
            v = json.loads(f["video"] or "{}")
            reason = ("locked as final" if await locks.is_locked(f["item_id"]) and not cfg["include_locked"] else
                      "still shared with a torrent" if (f.get("nlink") or 1) > 1 else
                      "not an .mkv" if not (f.get("local_path") or "").lower().endswith(".mkv") else
                      "already AV1" if v.get("codec") in MODERN else None)
            plan = hdr_plan(v, cfg, drop_dynamic)
            if not reason and not plan["ok"]:
                reason = plan["why"] or "Dolby Vision / HDR10+ – choose “Test without Dolby Vision / HDR10+” to keep HDR10 and drop it"
            if reason:
                out["skipped"] += 1
                await _save(f, "skipped", note=reason)
                await job.log("curatarr", f"{name}: skipped, {reason}", item_id=f["item_id"])
                await job.advance(message=f"{name}: skipped ({reason})")
                continue
            sub = Progress(job, i, len(rows), name if len(rows) > 1 else "")
            sub_test = lambda fr, text, step=False: sub(fr * 0.8, text, step)   # the search: 80 % of this file's bar
            res = await test(f, cfg, Path(td), job, sub_test)
            drop = bool(drop_dynamic and _hdr_kind(v) in ("dv", "hdr10plus"))
            worth = res["ok"] and (f["size"] or 1) - res["new_size"] >= (f["size"] or 0) * cfg["min_saving_pct"] / 100
            if res["ok"] and not worth:
                res = {**res, "ok": False, "note": f"would save less than {cfg['min_saving_pct']} %"}
            test_id = await record_test(f, tset, res, drop)
            common = {"attempts": json.dumps(res.get("attempts") or []), "test_seconds": res.get("test_seconds"),
                      "encoder": cfg.get("encoder"), "drop_dynamic": int(drop), "test_id": test_id, "settings": json.dumps(tset)}
            if worth:
                await make_clip(f, res["crf"], cfg, lambda fr, text, step=False: sub(0.8 + fr * 0.2, text, step), test_id)
                await _save(f, "tested", crf=res["crf"], quality=json.dumps(res["quality"]), old_size=f["size"],
                            new_size=res["new_size"], fps=res.get("seconds"), note=None, **common)
                await _propose(f, res)
                out["proposed"] += 1
                await job.log("ab-av1", f"{name}: CRF {res['crf']:g}, VMAF {res['quality']['mean']}, "
                              f"{f['size'] / 1e9:.1f} → about {res['new_size'] / 1e9:.1f} GB", level="success", item_id=f["item_id"])
            else:
                failed = (res.get("note") or "").startswith("ab-av1 failed")
                await _save(f, "failed" if failed else "unsuitable", note=res.get("note") or "would save too little",
                            quality=json.dumps(res.get("quality")), **common)
                out["failed" if failed else "not worth it"] += 1
                await job.log("ab-av1", f"{name}: {res.get('note')}", level="error" if failed else "info", item_id=f["item_id"])
            await job.advance(message=f"{name}: tested")
    return "Test: " + ", ".join(f"{n} {k}" for k, n in out.items() if n)


async def shrink_now(job, file_id: int) -> str:
    await job.set_total(1)
    """"Shrink now": the tested file encoded right away, outside the night window."""
    f = await db.fetchone("SELECT * FROM media_file WHERE id=?", (file_id,))
    st = await db.fetchone("SELECT * FROM shrink_state WHERE file_id=?", (file_id,))
    if not f or not st or st["status"] not in ("tested", "approved", "failed"):
        raise LookupError("Test it first")
    if _version(f) != st["version"]:
        raise ValueError("The file changed since the test; test it again")
    await _turn(job)
    try:
        return await encode(f, job, Progress(job, name=Path(f["plex_path"]).name))
    finally:
        _busy.release()
