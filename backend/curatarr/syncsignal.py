"""How sure can we be about a subtitle's timing? The measuring side of Clean & sync.

ffsubsync (and alass) do the aligning. This module only measures, so a decision can rest on more
than one tool's word, following what unattended syncing in Bazarr and ffsubsync learned the hard way:
a confidently wrong sync is worse than no change at all.

- Every signal is reduced to the same thing: a speech timeline at 100 samples a second. A subtitle
  is "speech" while a line is on screen; the audio is ffsubsync's own voice-activity detection,
  saved once per video file in /config/cache/vad (nothing is written next to the media).
- Against each signal, the subtitle is slid over a wide window (search wide) and three numbers come
  out (accept strictly):
    offset      where it fits best, in seconds (and the framerate factor, among the usual ones)
    prominence  how far that best fit stands out from all the other positions (robust z-score);
                a clear, single peak is high, noise and repetitive patterns are low
    ambiguity   the second-best position somewhere else, as a share of the best (1 = a tie)
- A signal is confident only when the peak is both prominent and unambiguous.
- The decision trusts, in order: a trusted subtitle reference (embedded track, Bazarr 100 %, or one
  you marked), then two independent signals that agree, then the audio alone only when it is
  very clear. Signals that clearly disagree go to you. When nothing is clear, nothing changes.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import numpy as np

RATE = 100                      # samples per second, as ffsubsync
# 23.976 / 24 / 25 and back: what a subtitle made for another release usually needs.
FRAMERATE_SCALES = [1.0, 24 / 23.976, 23.976 / 24, 25 / 24, 24 / 25, 25 / 23.976, 23.976 / 25]
WINDOW_S = 300                  # how far to look either way

# When a signal counts as confident. Subtitle-against-subtitle peaks are much sharper than
# subtitle-against-audio, so the audio needs more.
CONFIDENT = {
    "subtitle": {"prominence": 8.0, "ambiguity": 0.75, "fit": 0.5},
    "audio": {"prominence": 10.0, "ambiguity": 0.6, "fit": 0.45},
}
AUDIO_ALONE = {"prominence": 16.0, "ambiguity": 0.45, "fit": 0.5, "max_offset": 60.0}
AGREE_S = 0.3                   # two signals agree when their offsets are this close
IN_SYNC_S = 0.25                # closer than this is already right


# ---------------------------------------------------------------- timelines

def timeline(cues: list[tuple[float, float, str]], scale: float = 1.0, length: int | None = None) -> np.ndarray:
    end = int(max((e for _, e, _ in cues), default=0) * scale * RATE) + 1
    a = np.zeros(max(end, length or 0), np.float32)
    for s, e, _ in cues:
        a[max(0, int(s * scale * RATE)):max(0, int(e * scale * RATE))] = 1.0
    return a


def _cache() -> Path:
    from .subfix import _config
    p = _config() / "cache" / "vad"
    p.mkdir(parents=True, exist_ok=True)
    return p


AUDIO_START_S = 300            # skip the opening (logos, music)
AUDIO_LENGTH_S = 1500          # 25 minutes of audio is plenty for one offset, and fast to read
AUDIO_TIMEOUT_S = 900


def crop(cues: list, start: float, end: float) -> list:
    """The lines inside the stretch of audio that was read."""
    return [c for c in cues if c[0] >= start and c[1] <= end]


async def _duration(video: Path) -> float | None:
    from .subfix import _run
    code, out = await _run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(video)], timeout=60)
    try:
        return float(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None


async def audio_speech(media_file: dict, video: Path, job=None) -> tuple[np.ndarray, tuple[float, float], Path] | str:
    """ffsubsync's voice-activity timeline for part of the video: about 25 minutes after the opening,
    read with a seek so only that part of the file is read. Computed once per version of the file and
    kept in /config/cache/vad (ffsubsync saves it next to what it reads, so it reads a link to the video
    there). Returns (timeline in film time, (start, end), npz for ffsubsync), or why it couldn't."""
    try:
        st = video.stat()
    except OSError:
        return "video file not reachable"
    key = f"{media_file['id']}-{st.st_size}-{int(st.st_mtime)}"
    out, fail = _cache() / f"{key}.npz", _cache() / f"{key}.fail"
    if fail.exists():
        return f"audio couldn't be read before ({fail.read_text()[:120]})"
    if not out.exists():
        for old in list(_cache().glob(f"{media_file['id']}-*.npz")) + list(_cache().glob(f"{media_file['id']}-*.fail")):
            old.unlink(missing_ok=True)
        dur = await _duration(video) or 0
        start = min(AUDIO_START_S, dur * 0.1)
        length = max(60.0, min(AUDIO_LENGTH_S, dur - start - 30)) if dur else AUDIO_LENGTH_S
        work = _cache() / f"{key}.work"
        work.mkdir(exist_ok=True)
        link = work / f"video{video.suffix}"
        link.unlink(missing_ok=True)
        os.symlink(video, link)
        try:
            from .subfix import _run
            code, log = await _run(["ffsubsync", str(link), "--serialize-speech", "--start-seconds", str(int(start)),
                                    "--max-duration-seconds", str(int(length))], cwd=work, timeout=AUDIO_TIMEOUT_S, job=job)
            made = work / "video.npz"
            if code != 0 or not made.exists():
                fail.write_text("timed out" if code == 124 else (log.strip().splitlines() or ["ffsubsync failed"])[-1])
                return f"audio couldn't be read ({fail.read_text()[:120]})"
            part = np.load(made)["speech"].astype(np.float32)
            if part.max(initial=0) > 1:
                part = part / part.max()
            # ffsubsync's array starts at the seek point; put it back in film time.
            full = np.concatenate([np.zeros(int(start * RATE), np.float32), part])
            np.savez_compressed(out, speech=full, window=np.array([start, start + len(part) / RATE]))
        finally:
            for f in work.iterdir():
                f.unlink(missing_ok=True)
            work.rmdir()
    try:
        z = np.load(out)
        speech, window = z["speech"].astype(np.float32), tuple(float(x) for x in z["window"])
    except Exception:  # noqa: BLE001 - a broken or old cache file: make it again next time
        out.unlink(missing_ok=True)
        return "audio cache was broken; will be read again next time"
    return speech, window, out


# ---------------------------------------------------------------- measuring

def _xcorr(ref: np.ndarray, sub: np.ndarray, maxlag: int) -> tuple[np.ndarray, np.ndarray]:
    """c[k] = sum ref[t+k] * sub[t] for k in -maxlag..maxlag, via FFT."""
    size = 1 << (len(ref) + len(sub) - 1).bit_length()
    c = np.fft.irfft(np.fft.rfft(ref, size) * np.conj(np.fft.rfft(sub, size)), size)
    lags = np.arange(-maxlag, maxlag + 1)
    return lags, c[lags % size]


def measure(ref: np.ndarray, cues: list, window_s: float = WINDOW_S) -> dict:
    """Where the subtitle fits the reference best, and how clear that is."""
    best: dict | None = None
    now = None
    maxlag = int(window_s * RATE)
    for scale in FRAMERATE_SCALES:
        sub = timeline(cues, scale)
        total = float(sub.sum())
        if total < RATE * 30:            # under half a minute of lines: nothing to measure
            return {"usable": False, "why": "too few lines to measure"}
        if ref.sum() < RATE * 30:
            return {"usable": False, "why": "no speech found in the reference"}
        lags, vals = _xcorr(ref, sub, maxlag)
        vals = vals / total              # share of the subtitle's time that lands on reference speech
        i = int(np.argmax(vals))
        if scale == 1.0:
            now = float(vals[maxlag])
        med = float(np.median(vals))
        mad = float(np.median(np.abs(vals - med))) * 1.4826
        peak = float(vals[i])
        far = np.abs(lags - lags[i]) > 2 * RATE
        second = float(vals[far].max()) if far.any() else med
        cand = {"usable": True, "offset": round(float(lags[i]) / RATE, 2), "scale": round(scale, 5), "fit": round(peak, 3),
                "fit_now": None, "prominence": round((peak - med) / max(mad, 1e-4), 1),
                "ambiguity": round(max(0.0, (second - med) / max(peak - med, 1e-6)), 2)}
        # Another framerate only wins when it fits clearly better.
        if best is None or cand["fit"] > best["fit"] * (1.03 if scale != 1.0 else 1.0):
            best = cand
    best["fit_now"] = round(now, 3) if now is not None else None
    return best


def confident(m: dict, kind: str) -> bool:
    t = CONFIDENT[kind]
    return bool(m.get("usable") and m["prominence"] >= t["prominence"] and m["ambiguity"] <= t["ambiguity"] and m["fit"] >= t["fit"])


def _agree(a: dict, b: dict) -> bool:
    return abs(a["offset"] - b["offset"]) <= AGREE_S and abs(a["scale"] - b["scale"]) < 0.001


def decide(signals: list[dict]) -> dict:
    """signals: {"name", "kind": subtitle|audio, "trusted": bool, "path"?, "ref_id"?, "m": measure()}.

    Returns {"verdict": in_sync|shift|review|unsure, "basis": [...names], "offset", "scale",
    "target": the signal to sync against, "why"}."""
    conf = [s for s in signals if confident(s["m"], s["kind"])]
    trusted = [s for s in conf if s.get("trusted")]

    def result(verdict: str, basis: list[dict], why: str) -> dict:
        t = basis[0] if basis else None
        return {"verdict": verdict, "why": why, "basis": [b["name"] for b in basis],
                "offset": t["m"]["offset"] if t else None, "scale": t["m"]["scale"] if t else None,
                "target": t}

    if trusted:
        lead = trusted[0]
        clash = [s for s in trusted[1:] if not _agree(s["m"], lead["m"])]
        if clash:
            return result("review", [lead, clash[0]], "Two trusted references disagree on the timing")
        basis = [lead] + [s for s in conf if s is not lead and _agree(s["m"], lead["m"])]
    else:
        groups: list[list[dict]] = []
        for s in conf:
            for g in groups:
                if _agree(s["m"], g[0]["m"]):
                    g.append(s)
                    break
            else:
                groups.append([s])
        groups.sort(key=len, reverse=True)
        if not groups:
            return result("unsure", [], "No clear timing signal; left as it is")
        if len(groups[0]) >= 2:
            if len(groups) > 1 and len(groups[1]) >= 2:
                return result("review", groups[0][:1] + groups[1][:1], "The signals split into two camps")
            basis = groups[0]
            # A file whose own timing is the other camp is fine to override: two beat one.
        elif len(groups) == 1:
            lone = groups[0][0]
            a, m = AUDIO_ALONE, lone["m"]
            if not (lone["kind"] == "audio" and m["prominence"] >= a["prominence"] and m["ambiguity"] <= a["ambiguity"]
                    and m["fit"] >= a["fit"] and abs(m["offset"]) <= a["max_offset"]):
                if abs(m["offset"]) < IN_SYNC_S and m["scale"] == 1.0:
                    return result("in_sync", [lone], f"Fits the {lone['name']}")
                return result("unsure", [lone], f"Only the {lone['name']} gives a clear answer; left as it is")
            basis = [lone]
        else:
            return result("review", [g[0] for g in groups[:2]], "The signals disagree on the timing")
    lead = basis[0]["m"]
    if abs(lead["offset"]) < IN_SYNC_S and lead["scale"] == 1.0:
        return result("in_sync", basis, "Already in sync")
    return result("shift", basis, "")


def describe(sig: dict) -> dict:
    """What goes into the proposal's steps for one signal."""
    m = sig["m"]
    return {"name": sig["name"], "kind": sig["kind"], "trusted": bool(sig.get("trusted")),
            "confident": confident(m, sig["kind"]), **{k: m.get(k) for k in ("usable", "offset", "scale", "fit", "fit_now", "prominence", "ambiguity", "why")}}


async def measure_async(ref: np.ndarray, cues: list) -> dict:
    return await asyncio.to_thread(measure, ref, cues)
