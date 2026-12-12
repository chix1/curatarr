"""One subtitle per language, and putting it right with other people's tools.

Slots: each title wants one regular subtitle per wanted language. All tracks of a language
(external files, embedded tracks, SDH and forced versions) are candidates; copies of the same
text are grouped, and one winner is picked. Only the winner is cleaned and checked.

Fixing: the winner is copied to /config/work and run through the tools there:
- subcleaner (ads; downloaded into /config/tools on request, it has no licence to ship it)
- cleanit (OCR errors for English, tidy, hearing-impaired cues, styling)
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

TIDY_RULES = Path(__file__).parent / "data" / "cleanit-curatarr.yml"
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
        "cleanit": {"installed": bool(shutil.which("cleanit")), "what": "OCR errors (English) and hearing-impaired cues; tidy-up rules can be compared side by side"},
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


async def _run(args: list[str], cwd: Path | None = None, timeout: int = 600) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(*args, cwd=str(cwd) if cwd else None,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return 124, "timed out"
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


def plan(rows: list[dict], wanted: list[str]) -> dict:
    """Pick one winner per wanted language and say what every other track is.

    Order of preference: approved (an approved external file before an approved embedded track) >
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
            approved = bool(r.get("approved_at"))
            return (approved,
                    approved and r["kind"] == "external",   # two approved: the external file is the end state
                    usable,
                    not r["forced"],
                    not r["sdh"],
                    (r["score"] or 0) // 5,           # scores within 5 count as equal
                    r["kind"] == "embedded",
                    r["score"] or 0)
        best = max(cand, key=rank)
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
        return src, src
    if not sub.get("cache_path") or not Path(sub["cache_path"]).exists():
        raise LookupError("Read the embedded subtitles first")
    lang = sub["language"] or "und"
    return Path(sub["cache_path"]), video.parent / f"{video.stem}.{lang}.srt"


async def _reference(sub: dict) -> tuple[Path | None, str, bool]:
    """Another subtitle of the same file to time against, timing only, so any language works.
    An embedded text track was made for this very file, so it is trusted and the timing is fixed
    to match it. Another external file may be off itself, so then the difference is only reported."""
    rows = await db.fetchall("SELECT * FROM subtitle WHERE media_file_id=? AND id<>? AND status='ok' AND forced=0 "
                             "ORDER BY kind='embedded' DESC, score DESC", (sub["media_file_id"], sub["id"]))
    f = await db.fetchone("SELECT * FROM media_file WHERE id=?", (sub["media_file_id"],))
    local = f.get("local_path") or map_path(f["plex_path"], await db.get_setting("path_mappings"))
    for r in rows:
        if r["kind"] == "embedded" and r.get("cache_path") and Path(r["cache_path"]).exists():
            return Path(r["cache_path"]), f"embedded {(r['language'] or '').upper()} subtitle of this file", True
    for r in rows:
        if r["kind"] == "external" and local and (Path(local).parent / r["ref"]).exists():
            return Path(local).parent / r["ref"], f"the other external subtitle ({r['ref']})", False
    return None, "", False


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
        code, out = await _run(args_for(nxt), cwd=work)
        if code != 0 or not nxt.exists():
            steps.append({"tool": tool, "what": what, "error": out[-400:]})
            return
        after = _cues(nxt)
        ch = diff_cues(before, after)
        steps.append({"tool": tool, "what": what, "changed": len(ch), "changes": ch[:200]})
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
    # Spacing and punctuation (cleanit's tidy, or Curatarr's own rule set) is not part of this yet:
    # both are only shown side by side via compare_tidy() until they have been tested on real files.
    await job.advance(1, message="ffsubsync")
    ref, ref_name, trusted = await _reference(sub)
    sync = {"tool": "ffsubsync", "what": "Timing"}
    if ref:
        out_file = work / f"step4.{lang}.srt"
        code, out = await _run(["ffsubsync", str(ref), "-i", str(current), "-o", str(out_file)], cwd=work, timeout=900)
        off = re.search(r"offset seconds:\s*(-?[\d.]+)", out)
        scale = re.search(r"framerate scale factor:\s*([\d.]+)", out)
        sync.update({"reference": ref_name, "trusted": trusted,
                     "offset": float(off.group(1)) if off else None, "scale": float(scale.group(1)) if scale else None})
        if code != 0 or not out_file.exists():
            sync["error"] = out[-400:]
        elif not trusted:
            sync["changed"] = 0
            sync["applied"] = False
            off_by = abs(sync["offset"] or 0) >= 0.25 or abs((sync["scale"] or 1) - 1) > 0.001
            sync["note"] = ("Differs from the other subtitle; check in the lab which one is right" if off_by
                            else "Matches the other subtitle")
        elif abs(sync["offset"] or 0) >= 0.25 or abs((sync["scale"] or 1) - 1) > 0.001:
            sync["changed"] = len(_cues(out_file))
            sync["applied"] = True
            current = out_file
        else:
            sync["changed"] = 0
            sync["applied"] = False
    else:
        sync["skipped"] = "no other subtitle of this file to compare with; check by eye in the lab"
    steps.append(sync)

    # alass: when part of the film is off by a different amount (a cut scene, another release),
    # one shift for everything can't fix it. Only against an embedded subtitle of this very file.
    split = {"tool": "alass", "what": "Timing in parts"}
    if not alass_path().exists():
        split["skipped"] = "not installed (Settings → Subtitle tools)"
    elif not (ref and trusted):
        split["skipped"] = "needs an embedded subtitle of this file to compare with"
    else:
        out_file = work / f"step5.{lang}.srt"
        code, out = await _run([str(alass_path()), str(ref), str(current), str(out_file),
                                "--encoding-ref", "utf-8", "--encoding-inc", "utf-8"], cwd=work, timeout=900)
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


_RULE_HEADER = re.compile(r"^\s*<([^<>]+)>\s*$")
_STAMP = re.compile(r"(\d\d:\d\d:\d\d,\d{3}) -->")


def _rules_per_cue(debug: str) -> dict[float, list[str]]:
    """cleanit --debug prints '<rule[tag]> …' above each changed cue's timestamps."""
    out: dict[float, list[str]] = {}
    lines = debug.splitlines()
    for i, line in enumerate(lines[:-1]):
        if not _RULE_HEADER.match(line):
            continue
        m = _STAMP.search(lines[i + 1])
        if not m:
            continue
        h, mi, rest = m.group(1).split(":")
        sec, ms = rest.split(",")
        t = round(int(h) * 3600 + int(mi) * 60 + int(sec) + int(ms) / 1000, 2)
        names = [re.sub(r"\[[^\]]*\]$", "", n) for n in _RULE_HEADER.match(line).group(1).split()]
        out.setdefault(t, [])
        out[t] += [n for n in names if n not in out[t]]
    return out


async def compare_tidy(sub_id: int) -> dict:
    """Run cleanit's own tidy rules and Curatarr's rule set on the same copy of a subtitle and show
    what each would change. Nothing is saved: this is only for judging the rules."""
    sub = await db.fetchone("SELECT * FROM subtitle WHERE id=?", (sub_id,))
    if not sub:
        raise LookupError("Subtitle not found")
    src, _ = await _source(sub)
    work = _config() / "work" / f"tidy-{sub_id}"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    lang = (sub["language"] or "en")[:2]
    import ftfy
    import pysubs2
    raw = src.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", "replace")
    text = ftfy.fix_text(text, uncurl_quotes=False, fix_character_width=False, fix_latin_ligatures=False)
    base = work / f"base.{lang}.srt"
    pysubs2.SSAFile.from_string(text).save(str(base), format_="srt", encoding="utf-8")
    original = _cues(base)

    variants = {
        "cleanit": ["cleanit", "--debug", "-l", lang, "-t", "tidy"],
        "curatarr": ["cleanit", "--debug", "-c", str(TIDY_RULES), "-l", lang, "-t", "curatarr-tidy"],
    }

    async def run(name: str, args: list[str]):
        f = work / f"{name}.{lang}.srt"
        shutil.copy(base, f)
        code, out = await _run(args + [str(f)], cwd=work, timeout=300)
        if code != 0:
            return name, None, {}, out[-400:]
        return name, _cues(f), _rules_per_cue(out), None

    results = await asyncio.gather(*(run(n, a) for n, a in variants.items()))
    rows: dict[tuple, dict] = {}
    summary = {}
    for name, cues, rules, err in results:
        if err:
            summary[name] = {"error": err}
            continue
        changes = diff_cues(original, cues, limit=5000)
        summary[name] = {"changed": len(changes)}
        for c in changes:
            key = (c["t"], c["old"]) if c["old"] is not None else (c["t"], None, name)
            row = rows.setdefault(key, {"t": c["t"], "original": c["old"], "cleanit": None, "curatarr": None,
                                        "cleanit_rules": [], "curatarr_rules": []})
            row[name] = c["new"] if c["new"] is not None else ""
            row[f"{name}_rules"] = rules.get(c["t"], [])
    out = sorted(rows.values(), key=lambda r: r["t"])
    for r in out:
        r["same"] = r["cleanit"] == r["curatarr"]
    summary["differ"] = sum(1 for r in out if not r["same"])
    summary["lines"] = len(original)
    shutil.rmtree(work, ignore_errors=True)
    return {"subtitle_id": sub_id, "language": lang, "summary": summary, "rows": out}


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


async def apply(fix_id: int) -> dict:
    fix = await db.fetchone("SELECT * FROM subfix WHERE id=?", (fix_id,))
    if not fix or fix["status"] != "pending":
        raise LookupError("No open proposal")
    proposal, target = Path(fix["path"]), Path(fix["target"])
    if not proposal.exists():
        raise LookupError("The proposal file is gone; make a new one")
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
    await events.log("subtitles", f"Saved {target.name}" + (f" (original kept in /config/backup)" if backup else ""),
                     level="success", item_id=fix["item_id"])
    await _after_write(fix["item_id"])
    return {"ok": True, "target": target.name, "backup": bool(backup)}


async def undo(fix_id: int) -> dict:
    fix = await db.fetchone("SELECT * FROM subfix WHERE id=?", (fix_id,))
    if not fix or fix["status"] != "applied":
        raise LookupError("Nothing to undo")
    target = Path(fix["target"])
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
