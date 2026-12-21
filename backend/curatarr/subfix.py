"""One subtitle per language, and putting it right with other people's tools.

Slots: each title wants one regular subtitle per wanted language. All tracks of a language
(external files, embedded tracks, SDH and forced versions) are candidates; copies of the same
text are grouped, and one winner is picked. Only the winner is cleaned and checked.

Fixing: the winner is copied to /config/work and run through the tools there:
- subcleaner (ads; downloaded into /config/tools on request, it has no licence to ship it)
- cleanit (OCR errors for English, hearing-impaired cues)
- ffsubsync (timing, measured against another subtitle of the same title; timing only, so
  any language works as the reference)
Every step's changes are kept, the result is a proposal, and nothing is written next to the
video until it is accepted. The original is backed up in /config/backup first.
"""
import asyncio
import difflib
import io
import json
import os
import re
import shutil
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from . import db, events, jobs
from .paths import map_path
from .subtitles import analyse_text, similarity

import numpy as np

SUBCLEANER_ZIP = "https://codeload.github.com/KBlixt/subcleaner/zip/refs/heads/master"

SCHEMA = """
CREATE TABLE IF NOT EXISTS subfix (
    id          INTEGER PRIMARY KEY,
    subtitle_id INTEGER NOT NULL,
    item_id     INTEGER NOT NULL,
    created_at  TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending',   -- pending | applied | rejected | failed
    steps       TEXT,                              -- json list
    changes     TEXT,                              -- json list of changed lines
    path        TEXT,                              -- the proposed file in /config/work
    target      TEXT,                              -- where it will be written
    backup      TEXT,
    message     TEXT,
    score_before INTEGER,
    score_after  INTEGER
);
CREATE INDEX IF NOT EXISTS subfix_sub ON subfix(subtitle_id);
"""

_COLUMNS = {
    "source_size": "INTEGER",    # the subtitle file the proposal was made from
    "source_mtime": "REAL",
    "result_size": "INTEGER",    # the file Curatarr wrote when the proposal was saved
    "auto": "INTEGER NOT NULL DEFAULT 0",   # made by the automation
    "review": "TEXT",            # why the automation didn't save it
    "kind": "TEXT NOT NULL DEFAULT 'fix'",  # fix (Clean & sync) | translation
    "language": "TEXT",          # for a translation: the language it was translated into
}


async def migrate(conn):
    have = {r[1] for r in await (await conn.execute("PRAGMA table_info(subfix)")).fetchall()}
    for col, typ in _COLUMNS.items():
        if col not in have:
            await conn.execute(f"ALTER TABLE subfix ADD COLUMN {col} {typ}")


def _config() -> Path:
    from .db import CONFIG_DIR
    return CONFIG_DIR


# ---------------------------------------------------------------- tools

def subcleaner_path() -> Path:
    return _config() / "tools" / "subcleaner" / "subcleaner.py"


ALASS_VERSION = "v2.0.0"
ALASS_URL = f"https://github.com/kaegi/alass/releases/download/{ALASS_VERSION}/alass-linux64"


def alass_path() -> Path:
    return _config() / "tools" / "alass" / "alass"


def tools() -> dict:
    return {
        "subcleaner": {"installed": subcleaner_path().exists(), "what": "Removes ads (Swedish and English profiles)",
                       "note": "No licence, so it can't ship in the image; downloaded from GitHub into /config on request"},
        "cleanit": {"installed": bool(shutil.which("cleanit")), "what": "OCR errors (English) and hearing-impaired cues"},
        "ffsubsync": {"installed": bool(shutil.which("ffsubsync")), "what": "Timing and framerate, against another subtitle of the same title"},
        "alass": {"installed": alass_path().exists(), "what": "Timing that jumps part-way (cut scenes, another release): moves each part on its own",
                  "note": f"GPL; downloaded from its GitHub release ({ALASS_VERSION}, Linux 64-bit) into /config on request"},
    }


async def install_alass() -> dict:
    import httpx
    dest = alass_path()
    dest.parent.mkdir(parents=True, exist_ok=True)
    async with httpx.AsyncClient(timeout=180, follow_redirects=True) as client:
        resp = await client.get(ALASS_URL)
        resp.raise_for_status()
    if not resp.content.startswith(b"\x7fELF"):
        raise ValueError("The download is not a Linux program")
    tmp = dest.with_name("alass.new")
    tmp.write_bytes(resp.content)
    tmp.chmod(0o755)
    code, out = await _run([str(tmp), "--help"], timeout=30)
    if code != 0:
        tmp.unlink(missing_ok=True)
        raise ValueError(f"alass doesn't run in this container: {out[-200:]}")
    os.replace(tmp, dest)
    await events.log("tools", f"alass {ALASS_VERSION} downloaded from GitHub into /config/tools", level="success")
    return tools()["alass"]


def split_sections(before: list, after: list, min_cues: int = 3, tol: float = 0.3) -> list[dict]:
    """How alass moved the cues: consecutive runs that moved by about the same amount.
    Cues are compared by position; alass keeps the number and order of cues."""
    if len(before) != len(after) or not before:
        return []
    deltas = [round(a[0] - b[0], 2) for b, a in zip(before, after)]
    runs = []
    for i, d in enumerate(deltas):
        if runs and abs(d - runs[-1]["delta"]) <= tol:
            r = runs[-1]
            r["to"], r["cues"] = before[i][0], r["cues"] + 1
            r["delta"] = round(r["delta"] + (d - r["delta"]) / r["cues"], 2)
        else:
            runs.append({"from": before[i][0], "to": before[i][0], "delta": d, "cues": 1})
    # fold runs that are too short to be a real section into their neighbour
    merged = []
    for r in runs:
        if merged and (r["cues"] < min_cues or abs(r["delta"] - merged[-1]["delta"]) <= tol):
            m = merged[-1]
            m["to"], m["cues"] = r["to"], m["cues"] + r["cues"]
        else:
            merged.append(dict(r))
    return [{"from": round(m["from"], 1), "to": round(m["to"], 1), "delta": m["delta"], "cues": m["cues"]} for m in merged]


async def install_subcleaner() -> dict:
    import httpx
    dest = _config() / "tools" / "subcleaner"
    async with httpx.AsyncClient(timeout=120, follow_redirects=True) as client:
        resp = await client.get(SUBCLEANER_ZIP)
        resp.raise_for_status()
    tmp = dest.with_name("subcleaner.new")
    if tmp.exists():
        shutil.rmtree(tmp)
    with zipfile.ZipFile(io.BytesIO(resp.content)) as z:
        root = z.namelist()[0].split("/")[0]
        for name in z.namelist():
            rel = name[len(root) + 1:]
            if not rel or rel.endswith("/"):
                continue
            target = (tmp / rel).resolve()
            if not str(target).startswith(str(tmp.resolve())):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(z.read(name))
    if dest.exists():
        shutil.rmtree(dest)
    tmp.rename(dest)
    await events.log("tools", "subcleaner downloaded from GitHub into /config/tools", level="success")
    return tools()["subcleaner"]


async def _run(args: list[str], cwd: Path | None = None, timeout: int = 600, job=None) -> tuple[int, str]:
    """Run a tool. With a job, Stop takes effect within a couple of seconds, even mid-tool."""
    proc = await asyncio.create_subprocess_exec(*args, cwd=str(cwd) if cwd else None, stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    task = asyncio.ensure_future(proc.communicate())
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not task.done():
        await asyncio.wait({task}, timeout=2)
        if task.done():
            break
        if loop.time() > end or (job is not None and getattr(job, "stop_requested", False)):
            proc.kill()
            await asyncio.wait({task}, timeout=10)
            if job is not None and getattr(job, "stop_requested", False):
                await job.checkpoint()          # raises Stopped
            return 124, "timed out"
    out, _ = task.result()
    return proc.returncode, (out or b"").decode(errors="replace")


# ---------------------------------------------------------------- slots

async def _subs_of(item_id: int) -> list[dict]:
    return await db.fetchall(
        "SELECT s.*, i.kind AS item_kind FROM subtitle s JOIN item i ON i.id=s.item_id WHERE s.item_id=? ORDER BY s.id", (item_id,))


def _fp(row: dict) -> list[int]:
    try:
        return json.loads(row.get("metrics") or "{}").get("fp") or []
    except ValueError:
        return []


def usable_same(r: dict, best: dict) -> bool:
    return (r["status"] == "ok" and bool(r["forced"]) == bool(best["forced"]) and bool(r["sdh"]) == bool(best["sdh"])
            and (r["score"] or 0) >= (best["score"] or 0) - 10 and similarity(_fp(best), _fp(r)) >= 0.85)


def plan(rows: list[dict], wanted: list[str]) -> dict:
    """Pick one winner per wanted language and say what every other track is.

    Order of preference: an approved file >
    regular (not forced, not SDH) > SDH > forced; then score;
    then embedded text (made for this very file) over external. Image subtitles only win when
    nothing else exists, since they can't be checked or cleaned."""
    roles: dict[int, dict] = {}
    slots: dict[str, dict] = {}
    for lang in sorted({r["language"] for r in rows if r["language"]} | set(wanted)):
        cand = [r for r in rows if r["language"] == lang]
        if not cand:
            slots[lang] = {"winner": None, "state": "missing" if lang in wanted else "extra"}
            continue
        has_regular = any(not r["forced"] for r in cand)

        def rank(r):
            usable = r["status"] == "ok"
            return (bool(r.get("approved_at")) and r["kind"] == "external",   # files next to the video are the end state
                    usable,
                    not r["forced"],
                    not r["sdh"],
                    (r["score"] or 0) // 5,           # scores within 5 count as equal
                    r["kind"] == "embedded",
                    r["score"] or 0)
        best = max(cand, key=rank)
        if best["kind"] == "embedded" and best["status"] == "ok":
            # The goal is a file next to the video. When one with the same text is there already, that's the one.
            same_file = [r for r in cand if r["kind"] == "external" and usable_same(r, best)]
            if same_file:
                best = max(same_file, key=rank)
        unread = [r for r in cand if r["status"] == "embedded"]
        state = "approved" if best.get("approved_at") else "ok" if best["status"] == "ok" else "unread" if unread else "image"
        slots[lang] = {"winner": best["id"], "state": state, "wanted": lang in wanted, "unread": len(unread)}
        bfp = _fp(best)
        for r in cand:
            if r["id"] == best["id"]:
                roles[r["id"]] = {"role": "winner", "slot": lang}
                continue
            same = similarity(bfp, _fp(r)) if bfp else 0
            if r["forced"] and has_regular:
                role = "forced"
            elif same >= 0.85 and r["sdh"] and not best["sdh"]:
                role = "sdh_copy"
            elif same >= 0.85:
                role = "duplicate"
            elif r["status"] == "image":
                role = "image"
            elif r["status"] == "embedded":
                role = "unread"
            else:
                role = "alternative"
            roles[r["id"]] = {"role": role, "slot": lang, "same_as_winner": round(same, 2) if bfp else None}
        if lang not in wanted:
            for r in cand:
                roles[r["id"]]["role"] = "unwanted"
            slots[lang]["state"] = "extra"
    return {"slots": slots, "roles": roles}


async def plan_for_item(item_id: int) -> dict:
    wanted = await db.get_setting("subtitle_languages") or ["sv", "en"]
    return plan(await _subs_of(item_id), wanted)


# ---------------------------------------------------------------- proposals

def _cues(path: Path) -> list[tuple[float, float, str]]:
    import pysubs2
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", "replace")
    subs = pysubs2.SSAFile.from_string(text)
    return [(e.start / 1000, e.end / 1000, e.plaintext.strip()) for e in subs if not e.is_comment and e.plaintext.strip()]


# ---------------------------------------------------------------- confirming what a tool did
#
# A tool's word is not enough. subcleaner treats any line that occurs more than once as suspect and
# can take every copy of a short, ordinary line ("Så bra.") with a real ad; cleanit's hearing-impaired
# rule removes anything in brackets, also a translator's note. So each line a tool removes or changes
# must also pass Curatarr's own check, and the ones that don't are put back (and listed as kept).

def _words(t: str) -> int:
    return len(re.findall(r"\w+", t or ""))


def _ad_ok(text: str, start: float, end_of_film: float, ad_times: list[float]) -> tuple[bool, str]:
    from .subtitles import AD_RE
    if AD_RE.search(text):
        return True, ""
    edge = start < 180 or start > end_of_film - 180
    if edge and _words(text) <= 4 and any(abs(start - t) <= 30 for t in ad_times):
        return True, ""              # a short credit (a name) right next to a confirmed ad
    return False, "not an ad by Curatarr's check"


def _hi_rest(text: str) -> str:
    from .subtitles import HI_RE
    return re.sub(r"[\s\-–—.,:;!?]+", " ", HI_RE.sub(" ", text or "")).strip()


def _hi_removal_ok(text: str) -> tuple[bool, str]:
    from .subtitles import HI_RE
    if HI_RE.search(text or "") and _words(_hi_rest(text)) <= 1:
        return True, ""
    return False, "not a hearing-impaired cue (e.g. a translator's note)"


def _hi_edit_ok(old: str, new: str) -> tuple[bool, str]:
    import difflib
    norm = lambda t: re.sub(r"[\s\-–—.,:;!?]+", " ", t or "").strip().lower()
    if difflib.SequenceMatcher(None, norm(_hi_rest(old)), norm(new)).ratio() >= 0.9:
        return True, ""
    return False, "more than a hearing-impaired cue would go"


def _ocr_edit_ok(old: str, new: str) -> tuple[bool, str]:
    import difflib
    if difflib.SequenceMatcher(None, old or "", new or "").ratio() >= 0.7:
        return True, ""
    return False, "more than a character fix"


def _lone_dash(old: str, new: str) -> bool:
    dash = lambda t: sum(1 for l in t.splitlines() if re.match(r"\s*[-–]", l))
    return dash(new) == 1 and bool(re.match(r"\s*[-–]", new)) and dash(old) == 0


def reconcile(before: Path, after: Path, tool: str, what: str) -> list[dict]:
    """Put back what Curatarr can't confirm in a tool's output file. Returns what was kept."""
    import pysubs2
    def load(p):
        raw = p.read_bytes()
        try:
            return pysubs2.SSAFile.from_string(raw.decode("utf-8-sig"))
        except UnicodeDecodeError:
            return pysubs2.SSAFile.from_string(raw.decode("cp1252", "replace"))
    b, a = load(before), load(after)
    txt = lambda e: e.plaintext.strip()
    used: set[int] = set()
    removed, edited = [], []
    for e in b:
        if not txt(e):
            continue
        # The same line, possibly nudged in time (subcleaner evens out overlaps).
        same = next((i for i, x in enumerate(a) if i not in used and txt(x) == txt(e) and abs(x.start - e.start) <= 1000), None)
        if same is not None:
            used.add(same)
            continue
        other = next((i for i, x in enumerate(a) if i not in used and abs(x.start - e.start) <= 100), None)
        if other is not None:
            used.add(other)
            edited.append((e, a[other]))
        else:
            removed.append(e)
    kept, tidied = [], False
    end_of_film = max((e.end for e in b), default=0) / 1000
    ad_times = [e.start / 1000 for e in removed if tool == "subcleaner" and _ad_ok(txt(e), e.start / 1000, end_of_film, [])[0]]
    for e in removed:
        if tool == "subcleaner":
            ok, why = _ad_ok(txt(e), e.start / 1000, end_of_film, ad_times)
        elif tool == "cleanit" and "Hearing" in what:
            ok, why = _hi_removal_ok(txt(e))
        else:
            ok, why = False, "removed by a step that should only fix characters"
        if not ok:
            a.append(e.copy())
            kept.append({"t": e.start / 1000, "text": txt(e), "why": why})
    for e, x in edited:
        if tool == "cleanit" and "Hearing" in what:
            ok, why = _hi_edit_ok(txt(e), txt(x))
        elif tool == "cleanit":
            ok, why = _ocr_edit_ok(txt(e), txt(x))
        else:
            ok, why = True, ""
        if not ok:
            x.text = e.text
            kept.append({"t": e.start / 1000, "text": txt(e), "why": why})
        elif tool == "cleanit" and "Hearing" in what and _lone_dash(txt(e), txt(x)):
            # "JOHN: Hello." became "- Hello.": a dialogue dash with nobody to answer it.
            x.text = re.sub(r"^((?:\{[^}]*\}|<[^>]+>)*)\s*[-–]\s*", r"\1", x.text)
            tidied = True
    if kept or tidied:
        a.sort()
        a.save(str(after), format_="srt", encoding="utf-8")
    return sorted(kept, key=lambda k: k["t"])


def diff_cues(before: list, after: list, limit: int = 400) -> list[dict]:
    """Lines that differ between two versions, matched by text so renumbering doesn't count."""
    a = [c[2] for c in before]
    b = [c[2] for c in after]
    out = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        if op == "replace" and (i2 - i1) == (j2 - j1):
            for k in range(i2 - i1):
                out.append({"t": round(before[i1 + k][0], 2), "old": a[i1 + k], "new": b[j1 + k]})
        else:
            for k in range(i1, i2):
                out.append({"t": round(before[k][0], 2), "old": a[k], "new": None})
            for k in range(j1, j2):
                out.append({"t": round(after[k][0], 2), "old": None, "new": b[k]})
        if len(out) >= limit:
            break
    return out[:limit]


async def _source(sub: dict) -> tuple[Path, Path]:
    """The subtitle's current text, and where an accepted version goes."""
    f = await db.fetchone("SELECT * FROM media_file WHERE id=?", (sub["media_file_id"],))
    local = f.get("local_path") or map_path(f["plex_path"], await db.get_setting("path_mappings"))
    if not local:
        raise LookupError("The video file is not reachable inside the container")
    video = Path(local)
    if sub["kind"] == "external":
        src = video.parent / sub["ref"]
        # Without its cues an SDH file is a regular subtitle, so it's saved under the regular name.
        lang = sub["language"]
        if sub.get("sdh") and lang and not sub.get("forced"):
            return src, video.parent / f"{video.stem}.{lang}.srt"
        return src, src
    if not sub.get("cache_path") or not Path(sub["cache_path"]).exists():
        raise LookupError("Read the embedded subtitles first")
    lang = sub["language"] or "und"
    return Path(sub["cache_path"]), video.parent / f"{video.stem}.{lang}.srt"


def _stamp(r: dict) -> str:
    return f"{r.get('size')}:{r.get('mtime')}"


def _full_score(v) -> bool:
    try:
        return float(str(v).rstrip("%")) >= 99.9
    except (TypeError, ValueError):
        return False


async def _signals(sub: dict, cues: list, job=None) -> tuple[list[dict], dict]:
    """Every timing signal for this subtitle: the file's other subtitles (trusted or not) and,
    when no trusted subtitle gives a clear answer, the audio. Returns (signals, video info)."""
    from . import syncsignal
    rows = await db.fetchall("SELECT * FROM subtitle WHERE media_file_id=? AND id<>? AND status='ok' AND forced=0 "
                             "ORDER BY kind='embedded' DESC, score DESC", (sub["media_file_id"], sub["id"]))
    f = await db.fetchone("SELECT * FROM media_file WHERE id=?", (sub["media_file_id"],))
    local = f.get("local_path") or map_path(f["plex_path"], await db.get_setting("path_mappings"))
    scores: dict = {}
    if any(r["kind"] == "external" for r in rows):
        try:
            from . import bazarr
            scores = await asyncio.wait_for(bazarr.file_scores(sub["item_id"]), timeout=8)
        except Exception:  # noqa: BLE001 - no Bazarr or not in it: no scores
            scores = {}
    signals = []
    for r in rows[:5]:
        if r["kind"] == "embedded":
            if not (r.get("cache_path") and Path(r["cache_path"]).exists()):
                continue
            path, name, trusted = Path(r["cache_path"]), f"embedded {(r['language'] or '').upper()} subtitle", True
        else:
            if not local or not (Path(local).parent / r["ref"]).exists():
                continue
            path = Path(local).parent / r["ref"]
            if r.get("timing_ok") and r["timing_ok"] == _stamp(r):
                name, trusted = f"{r['ref']} (you marked it right)", True
            elif _full_score((scores.get(r["ref"]) or {}).get("score")):
                name, trusted = f"{r['ref']} (Bazarr 100 %)", True
            else:
                name, trusted = r["ref"], False
        try:
            ref = syncsignal.timeline(_cues(path))
        except Exception:  # noqa: BLE001 - unreadable: not a signal
            continue
        signals.append({"name": name, "kind": "subtitle", "trusted": trusted, "path": path, "ref_id": r["id"],
                        "m": await syncsignal.measure_async(ref, cues)})
    if not any(s["trusted"] for s in signals):
        # Tracks that were in the video before they were removed (their text is kept).
        from . import versions
        for r in await versions.as_references(sub["item_id"], f.get("duration")):
            signals.append({"name": r["name"], "kind": "subtitle", "trusted": r["trusted"], "path": r["path"], "ref_id": None,
                            "m": await syncsignal.measure_async(syncsignal.timeline(_cues(r["path"])), cues)})
    clear = [s for s in signals if syncsignal.confident(s["m"], "subtitle")]
    clear_trusted = any(s["trusted"] for s in clear)
    # The audio costs reading part of the video, so only when it can change the outcome: no trusted
    # reference is clear, and no clear subtitle already says this one is in sync (then nothing changes).
    in_sync = any(abs(s["m"]["offset"]) < syncsignal.IN_SYNC_S and s["m"]["scale"] == 1.0 for s in clear)
    cfg = await db.get_setting("subtitle_autofix") or {}
    if not clear_trusted and not in_sync and cfg.get("use_audio", True) and local and Path(local).exists():
        if job is not None:
            await job.message("reading part of the audio (once per film)")
        got = await syncsignal.audio_speech(f, Path(local), job=job)
        if isinstance(got, str):
            signals.append({"name": "audio", "kind": "audio", "trusted": False, "path": None, "ref_id": None,
                            "m": {"usable": False, "why": got}})
        else:
            speech, window, npz = got
            signals.append({"name": "audio", "kind": "audio", "trusted": False, "path": npz, "ref_id": None,
                            "m": await syncsignal.measure_async(speech, syncsignal.crop(cues, *window))})
    return signals, {"local": local}


async def choose_timing(job: jobs.Job, fix_id: int, choice: str) -> str:
    """The user's answer when two subtitles disagree on timing. The one picked as right is remembered
    (until that file changes) and the other one gets a new proposal synced to it."""
    fx = await db.fetchone("SELECT * FROM subfix WHERE id=?", (fix_id,))
    if not fx:
        raise LookupError("Proposal not found")
    sync = next((s for s in json.loads(fx["steps"] or "[]") if s.get("tool") == "ffsubsync"), {})
    this_id, other_id = fx["subtitle_id"], sync.get("reference_id")
    if not other_id:
        raise LookupError("Run the proposal again first")
    right, wrong = (this_id, other_id) if choice == "this" else (other_id, this_id)
    r = await db.fetchone("SELECT * FROM subtitle WHERE id=?", (right,))
    if not r or r["kind"] != "external":
        raise LookupError("That subtitle is gone")
    await db.execute("UPDATE subtitle SET timing_ok=? WHERE id=?", (_stamp(r), right))
    await db.execute("UPDATE subtitle SET timing_ok=NULL WHERE id=?", (wrong,))
    if choice == "this":
        await db.execute("UPDATE subfix SET status='rejected' WHERE id=? AND status='pending'", (fix_id,))
    await job.log("subtitles", f"Timing of {r['ref']} marked as right", item_id=fx["item_id"])
    return await propose(job, wrong)


async def propose(job: jobs.Job, sub_id: int) -> str:
    sub = await db.fetchone("SELECT * FROM subtitle WHERE id=?", (sub_id,))
    if not sub:
        raise LookupError("Subtitle not found")
    src, target = await _source(sub)
    work = _config() / "work" / str(sub_id)
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    lang = (sub["language"] or "en")[:2]
    current = work / f"step0.{lang}.srt"
    # Normalise to UTF-8 SRT once, so every tool reads the same thing.
    import ftfy
    import pysubs2
    raw = src.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", "replace")
    # Only repair broken characters: keep curly quotes (”), dashes and the like as the subtitler wrote them.
    fixed = ftfy.fix_text(text, uncurl_quotes=False, fix_character_width=False, fix_latin_ligatures=False)
    pysubs2.SSAFile.from_string(fixed).save(str(current), format_="srt", encoding="utf-8")
    original = _cues(current)
    steps = [{"tool": "ftfy", "what": "Broken characters",
              "changed": len(diff_cues(_cues_from_text(text), _cues_from_text(fixed))) if fixed != text else 0}]

    async def step(n: int, tool: str, what: str, args_for) -> None:
        nonlocal current
        nxt = work / f"step{n}.{lang}.srt"
        shutil.copy(current, nxt)
        before = _cues(current)
        code, out = await _run(args_for(nxt), cwd=work, job=job)
        if code != 0 or not nxt.exists():
            steps.append({"tool": tool, "what": what, "error": out[-400:]})
            return
        kept = reconcile(current, nxt, tool, what)
        after = _cues(nxt)
        ch = diff_cues(before, after)
        steps.append({"tool": tool, "what": what, "changed": len(ch), "changes": ch[:200], "kept": kept[:200]})
        current = nxt

    await job.set_total(4)
    if subcleaner_path().exists():
        await job.advance(0, message="subcleaner: ads")
        await step(1, "subcleaner", "Ads", lambda f: [sys.executable, str(subcleaner_path()), str(f), "-l", lang, "--no-log", "--silent"])
    else:
        steps.append({"tool": "subcleaner", "what": "Ads", "skipped": "not installed (Settings → Subtitle tools)"})
    await job.advance(1, message="cleanit")
    # Only cleanit's rules that fix something real. Its "tidy" rules follow English style and change
    # Swedish dialogue dashes and spacing for the worse, and "no-style" drops italics, which often
    # mean something (songs, voices off screen), so neither is used.
    if lang == "en":
        await step(2, "cleanit", "OCR errors", lambda f: ["cleanit", "-l", lang, "-t", "ocr", str(f)])
    await step(3, "cleanit", "Hearing-impaired cues", lambda f: ["cleanit", "-l", lang, "-t", "no-sdh", str(f)])
    await job.advance(1, message="ffsubsync")
    from . import syncsignal
    await job.message("measuring the timing")
    if sub["kind"] == "embedded":
        # Made for this very file: nothing outside it knows the timing better.
        signals, dec = [], {"verdict": "in_sync", "basis": ["the video it came from"], "offset": 0.0, "scale": 1.0, "target": None,
                            "why": "Came with this video, so its timing is left alone"}
    else:
        signals, _ = await _signals(sub, _cues(current), job=job)
        dec = syncsignal.decide(signals)
    ref_sig = dec["target"]
    sync = {"tool": "ffsubsync", "what": "Timing", "signals": [syncsignal.describe(x) for x in signals],
            "verdict": dec["verdict"], "basis": dec["basis"], "note": dec["why"] or None,
            "reference": ref_sig["name"] if ref_sig else None, "reference_id": ref_sig.get("ref_id") if ref_sig else None,
            "trusted": bool(ref_sig and ref_sig.get("trusted")), "offset": dec["offset"], "scale": dec["scale"],
            "applied": False, "changed": 0}
    if dec["verdict"] == "review":
        # The two sides, so you can pick: the other subtitle file if one of them is a file.
        other = next((x for x in signals if x["name"] in dec["basis"] and x.get("ref_id")), None)
        sync.update({"differs": True, "reference_id": other["ref_id"] if other else None,
                     "reference": other["name"] if other else sync["reference"]})
    elif dec["verdict"] == "shift" and ref_sig and ref_sig.get("path"):
        out_file = work / f"step4.{lang}.srt"
        await job.message("ffsubsync")
        code, out = await _run(["ffsubsync", str(ref_sig["path"]), "-i", str(current), "-o", str(out_file),
                                "--max-offset-seconds", str(syncsignal.WINDOW_S)], cwd=work, timeout=900, job=job)
        if code != 0 or not out_file.exists():
            sync["error"] = out[-400:]
        else:
            # Check the result instead of trusting the tool: it must now fit the reference where it should.
            if ref_sig["kind"] == "subtitle":
                after = await syncsignal.measure_async(syncsignal.timeline(_cues(Path(ref_sig["path"]))), _cues(out_file))
            else:
                z = np.load(ref_sig["path"])
                after = await syncsignal.measure_async(z["speech"].astype(np.float32),
                                                       syncsignal.crop(_cues(out_file), *(float(x) for x in z["window"])))
            sync["check"] = {k: after.get(k) for k in ("offset", "scale", "fit", "prominence")}
            if after.get("usable") and abs(after["offset"]) < syncsignal.IN_SYNC_S and after["scale"] == 1.0:
                sync.update({"applied": True, "changed": len(_cues(out_file))})
                current = out_file
            else:
                sync.update({"verdict": "review", "differs": False,
                             "note": f"ffsubsync's result does not fit the {ref_sig['name']} (off by {after.get('offset')} s); check by hand"})
    elif dec["verdict"] == "unsure" and not signals:
        sync["note"] = "Nothing to compare with (no other subtitle, no usable audio); left as it is"
    steps.append(sync)

    # alass: when part of the film is off by a different amount (a cut scene, another release),
    # one shift for everything can't fix it. Only against an embedded subtitle of this very file.
    split = {"tool": "alass", "what": "Timing in parts"}
    if not alass_path().exists():
        split["skipped"] = "not installed (Settings → Subtitle tools)"
    elif not (ref_sig and ref_sig.get("trusted") and ref_sig["kind"] == "subtitle" and dec["verdict"] in ("shift", "in_sync")):
        split["skipped"] = "needs a trusted subtitle of this file to compare with"
    else:
        out_file = work / f"step5.{lang}.srt"
        code, out = await _run([str(alass_path()), str(ref_sig["path"]), str(current), str(out_file),
                                "--encoding-ref", "utf-8", "--encoding-inc", "utf-8"], cwd=work, timeout=900, job=job)
        if code != 0 or not out_file.exists():
            split["error"] = out[-400:]
        else:
            sections = split_sections(_cues(current), _cues(out_file))
            moved = [x for x in sections if abs(x["delta"]) >= 0.3]
            split["sections"] = sections
            if len(sections) > 1 and moved:
                split.update({"applied": True, "changed": sum(x["cues"] for x in moved)})
                current = out_file
            else:
                split.update({"applied": False, "changed": 0,
                              "note": "One timing fits the whole film" if len(sections) <= 1 else "No part needs moving"})
    steps.append(split)
    await job.advance(1)

    final = _cues(current)
    changes = diff_cues(original, final)
    proposal = work / f"proposal.{lang}.srt"
    shutil.copy(current, proposal)
    res = analyse_text(proposal.read_bytes(), "srt", sub["language"], None, bool(sub["forced"]))
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    await db.execute("UPDATE subfix SET status='rejected' WHERE subtitle_id=? AND status='pending' AND kind='fix'", (sub_id,))
    nothing = not changes and not sync.get("applied") and not split.get("applied") and src == target
    await db.execute(
        "INSERT INTO subfix (subtitle_id, item_id, created_at, status, steps, changes, path, target, message, score_before, score_after, "
        "source_size, source_mtime) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (sub_id, sub["item_id"], now, "pending", json.dumps(steps), json.dumps(changes), str(proposal), str(target),
         "Nothing to change" if nothing else None, sub["score"], res.get("score"), sub["size"], sub["mtime"]))
    msg = (f"Proposal for {sub['ref'] if sub['kind'] == 'external' else 'embedded ' + (sub['language'] or '')}: "
           f"{len(changes)} lines changed" + (f", timing moved {sync.get('offset')} s" if sync.get("applied") else "")
           + (f", timing fixed in {len(split.get('sections') or [])} parts" if split.get("applied") else ""))
    await job.log("subtitles", msg, level="success", item_id=sub["item_id"])
    events.item_changed(sub["item_id"], None)
    return msg


def _cues_from_text(text: str) -> list:
    import pysubs2
    try:
        subs = pysubs2.SSAFile.from_string(text)
    except Exception:  # noqa: BLE001
        return []
    return [(e.start / 1000, e.end / 1000, e.plaintext.strip()) for e in subs if not e.is_comment and e.plaintext.strip()]


async def proposals_for_item(item_id: int) -> list[dict]:
    rows = await db.fetchall("SELECT * FROM subfix WHERE item_id=? AND status IN ('pending','applied') ORDER BY id DESC", (item_id,))
    out, seen = [], set()
    for r in rows:
        key = (r["subtitle_id"], "fix") if r["kind"] != "translation" else ("translation", r["language"])
        if key in seen:
            continue
        seen.add(key)
        out.append({**{k: r[k] for k in ("id", "subtitle_id", "status", "created_at", "target", "message", "score_before",
                                         "score_after", "backup", "auto", "review", "kind", "language")},
                    "target_name": Path(r["target"]).name if r["target"] else None,
                    "steps": json.loads(r["steps"] or "[]"), "changes": json.loads(r["changes"] or "[]")})
    return out


def in_words(src: dict | None, fix: dict) -> str:
    """What was done to get this file, for the history: where it came from and what each tool changed."""
    steps, parts = json.loads(fix["steps"] or "[]"), []
    if fix["kind"] == "translation":
        return "Translated with Lingarr"
    if src and src["kind"] == "embedded":
        parts.append(f"From track {int(src['ref']) + 1} inside the video" + (" (hearing-impaired)" if src["sdh"] else ""))
    elif src:
        parts.append(f"From {src['ref']}")
    for s in steps:
        n = s.get("changed") or 0
        if s["tool"] == "ftfy" and n:
            parts.append(f"{n} lines with broken characters repaired")
        elif s["tool"] == "subcleaner" and n:
            parts.append(f"{n} ad line{'s' if n != 1 else ''} removed (subcleaner)")
        elif s["tool"] == "cleanit" and n:
            parts.append(f"{n} lines with hearing-impaired cues cleaned (cleanit)" if "Hearing" in s["what"] else f"{n} OCR errors fixed (cleanit)")
        elif s["tool"] == "ffsubsync" and s.get("applied"):
            parts.append(f"moved {s.get('offset')} s" + (f" and framerate ×{s['scale']}" if (s.get("scale") or 1) != 1 else "")
                         + f" to fit {(s.get('basis') or ['?'])[0]} (ffsubsync)")
        elif s["tool"] == "ffsubsync" and s.get("verdict") == "in_sync" and src and src["kind"] != "embedded":
            parts.append("already in sync")
        elif s["tool"] == "alass" and s.get("applied"):
            parts.append(f"timing fixed in {len(s.get('sections') or [])} parts (alass)")
    return " · ".join(parts)


async def apply(fix_id: int) -> dict:
    fix = await db.fetchone("SELECT * FROM subfix WHERE id=?", (fix_id,))
    if not fix or fix["status"] != "pending":
        raise LookupError("No open proposal")
    proposal, target = Path(fix["path"]), Path(fix["target"])
    if not proposal.exists():
        raise LookupError("The proposal file is gone; make a new one")
    from . import versions
    await versions.keep_all(fix["item_id"])
    await versions.keep_file(fix["item_id"], target)
    backup = None
    if target.exists():
        bdir = _config() / "backup" / str(fix["item_id"])
        bdir.mkdir(parents=True, exist_ok=True)
        backup = bdir / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}.{target.name}"
        shutil.copy2(target, backup)
    tmp = target.with_name(target.name + ".curatarr-tmp")
    shutil.copy(proposal, tmp)
    os.replace(tmp, target)
    await db.execute("UPDATE subfix SET status='applied', backup=?, result_size=? WHERE id=?",
                     (str(backup) if backup else None, target.stat().st_size, fix_id))
    src = await db.fetchone("SELECT * FROM subtitle WHERE id=?", (fix["subtitle_id"],))
    await versions.keep_file(fix["item_id"], target, how=in_words(src, fix))
    for lang, p in (await versions.pins(fix["item_id"])).items():
        if p["name"] == target.name:            # you saved a new text over an approved file: that's the approved one now
            await versions.pin(fix["item_id"], lang, target, p["by"])
    await events.log("subtitles", f"Saved {target.name}" + (f" (original kept in /config/backup)" if backup else ""),
                     level="success", item_id=fix["item_id"])
    await _after_write(fix["item_id"])
    return {"ok": True, "target": target.name, "backup": bool(backup)}


async def undo(fix_id: int) -> dict:
    fix = await db.fetchone("SELECT * FROM subfix WHERE id=?", (fix_id,))
    if not fix or fix["status"] != "applied":
        raise LookupError("Nothing to undo")
    target = Path(fix["target"])
    from . import versions
    await versions.keep_file(fix["item_id"], target)
    got = next((l for l, p in (await versions.pins(fix["item_id"])).items() if p["name"] == target.name), None)
    if got:
        await versions.unpin(fix["item_id"], got)
    if fix["backup"] and Path(fix["backup"]).exists():
        shutil.copy2(fix["backup"], target)
        msg = f"Put the original {target.name} back"
    elif target.exists():
        target.unlink()
        msg = f"Removed {target.name} again (it did not exist before)"
    else:
        msg = "Nothing to undo"
    await db.execute("UPDATE subfix SET status='rejected' WHERE id=?", (fix_id,))
    await events.log("subtitles", msg, item_id=fix["item_id"])
    await _after_write(fix["item_id"])
    return {"ok": True, "message": msg}


async def reject(fix_id: int) -> dict:
    await db.execute("UPDATE subfix SET status='rejected' WHERE id=? AND status='pending'", (fix_id,))
    return {"ok": True}


async def _after_write(item_id: int):
    """Read the title's subtitles again, and let Bazarr and Plex see the change."""
    from . import bazarr, library, subtitles
    job_id = await jobs.start("subtitles", "Analyse subtitles", lambda job: subtitles.analyse(job, item_id=item_id),
                              item_id=item_id, exclusive=False)
    try:
        t = await bazarr._target(item_id)
        client = await bazarr._client()
        if t["kind"] == "movie":
            await client.request("PATCH", "/api/movies", data={"radarrid": t["radarr_id"], "action": "scan-disk"})
        else:
            await client.request("PATCH", "/api/series", data={"seriesid": t["series_id"], "action": "scan-disk"})
    except Exception:  # noqa: BLE001 - Bazarr is optional here
        pass
    try:
        item = await db.fetchone("SELECT plex_key FROM item WHERE id=?", (item_id,))
        conn = await library.plex_connection()
        if item and conn:
            from .clients.services import client_for
            await client_for(conn).request("PUT", f"/library/metadata/{item['plex_key']}/refresh")
    except Exception:  # noqa: BLE001
        pass
    return job_id
