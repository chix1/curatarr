"""Clean & sync on its own: the same tools as the button, saved only when the result is clearly safe.

Built so it can run over thousands of files and only the truly doubtful ones reach you:

Timing (see syncsignal): no fixed limit in seconds. A move is made only when the evidence is clear:
a trusted subtitle reference that fits unmistakably, or two independent signals (another subtitle,
the audio) that agree, or the audio alone when it is very clear. The result is measured again
before it counts. Signals that disagree go to you; when nothing is clear, nothing changes.

Text: judged by what kind of change it is, not by how many lines changed. Removing
hearing-impaired cues and ads is the point of the tools, so that is fine in any amount, with guards
(ads are few, most of the dialogue stays, a removed line has to look like a cue). Character fixes
must be small. Anything else changed is "other", and only a few of those are allowed.

Safety: the original is kept in /config/backup (Undo works as for the button); the saved file is
measured again and put back if it is off; a run that looks unusual (many doubtful files, failed
checks or errors) stops itself and pauses the automation until you resume it; and a test run shows
what would happen without saving anything.
"""
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from . import db, events, jobs
from .syncsignal import FRAMERATE_SCALES

DEFAULTS = {"max_offset_s": 120.0, "max_ads": 10, "min_kept_pct": 60, "max_other_pct": 2, "use_audio": True, "batch": 200}
# The run stops itself when, after this many files, more than this share needs you or checks fail.
BREAKER = {"after": 25, "review_share": 0.5, "failed_checks": 3, "errors": 10}
CUE = re.compile(r"[\[\(♪#*]|^\s*-?\s*[A-ZÅÄÖ][A-ZÅÄÖ0-9 .'\-]{1,30}:")


class _Quiet:
    """Passes a batch job to propose(): the batch keeps its own progress, and the job's message shows
    which file and which step it is on, so a slow step is visible."""
    def __init__(self, job: jobs.Job):
        self._job = job
        self.id = job.id
        self.where = ""

    @property
    def stop_requested(self):
        return self._job.stop_requested

    async def set_total(self, *_a, **_k):
        pass

    async def advance(self, *_a, message=None, **_k):
        if message:
            await self.message(message)
        await self._job.checkpoint()

    async def message(self, text):
        await self._job.message(f"{self.where} – {text}" if self.where else text)

    async def checkpoint(self):
        await self._job.checkpoint()

    async def log(self, *a, **k):
        await self._job.log(*a, **k)


async def _settings() -> dict:
    s = dict(await db.get_setting("subtitle_autofix") or {})
    if "max_ads" not in s:          # settings from before the measuring: their 5 s limit was the old way
        s.pop("max_offset_s", None)
    return {**DEFAULTS, **{k: v for k, v in s.items() if k in DEFAULTS}}


async def paused() -> dict | None:
    return await db.get_setting("subtitle_autofix_paused") or None


async def resume() -> dict:
    await db.set_setting("subtitle_autofix_paused", None)
    await events.log("subtitles", "Automatic Clean & sync resumed")
    return {"ok": True}


def _looks_like_cue(text: str | None) -> bool:
    t = (text or "").strip()
    return bool(t) and (bool(CUE.search(t)) or (t.upper() == t and any(c.isalpha() for c in t)))


def _ratio(a: str | None, b: str | None) -> float:
    import difflib
    return difflib.SequenceMatcher(None, a or "", b or "").ratio()


def text_verdict(steps: list[dict], lines_before: int, lines_after: int, cfg: dict) -> tuple[bool, str, dict]:
    """(fine?, reason, counts) for the text changes, by kind of change."""
    counts = {"ads": 0, "cues": 0, "characters": 0, "other": 0}
    for st in steps:
        tool, what, ch = st.get("tool"), st.get("what") or "", st.get("changes") or []
        if tool == "subcleaner":
            counts["ads"] += st.get("changed") or 0
        elif tool == "cleanit" and "Hearing" in what:
            for c in ch:
                if c.get("new") is None and not _looks_like_cue(c.get("old")):
                    counts["other"] += 1          # a whole line gone that doesn't look like a cue
                else:
                    counts["cues"] += 1
        elif tool == "cleanit" and "OCR" in what:
            for c in ch:
                if c.get("old") is not None and c.get("new") is not None and _ratio(c["old"], c["new"]) >= 0.7:
                    counts["characters"] += 1
                else:
                    counts["other"] += 1
    n = max(lines_before, 1)
    if counts["ads"] > cfg["max_ads"]:
        return False, f"{counts['ads']} lines removed as ads; more than usual", counts
    if lines_after / n * 100 < cfg["min_kept_pct"]:
        return False, f"Only {lines_after / n * 100:.0f}% of the lines would be left", counts
    if counts["other"] > max(2, n * cfg["max_other_pct"] / 100):
        return False, f"{counts['other']} lines would change in ways that are not cues, ads or character fixes", counts
    return True, "", counts


def judge(fix: dict, lines_before: int, cfg: dict) -> tuple[bool, str]:
    """(save?, reason). fix is a subfix row with steps and changes decoded."""
    steps, changes = fix["steps"], fix["changes"]
    for st in steps:
        if st.get("error"):
            return False, f"{st['tool']} failed"
    if fix.get("message") == "Nothing to change":
        return False, "Nothing to change"
    sync = next((s for s in steps if s.get("tool") == "ffsubsync"), {})
    if sync.get("verdict") == "review":
        return False, sync.get("note") or "Timing needs a look"
    if sync.get("applied"):
        if "verdict" not in sync and not sync.get("trusted"):     # a proposal made before the measuring
            return False, "Timing would be moved against another external file"
        if abs(sync.get("offset") or 0) > cfg["max_offset_s"]:
            return False, f"Timing would move {sync.get('offset')} s, more than {cfg['max_offset_s']} s"
        scale = sync.get("scale") or 1
        if not any(abs(scale - f) < 0.0015 for f in FRAMERATE_SCALES):
            return False, f"Unusual framerate change (×{scale})"
    elif "verdict" not in sync and (sync.get("note") or "").startswith("Differs"):
        return False, "Timing differs from the other subtitle"
    parts = next((s for s in steps if s.get("tool") == "alass"), {})
    if parts.get("applied"):
        return False, f"Timing would be fixed in {len(parts.get('sections') or [])} parts; check a few places in the lab"
    if fix.get("score_before") is not None and fix.get("score_after") is not None and fix["score_after"] < fix["score_before"]:
        return False, f"Score would go down ({fix['score_before']} → {fix['score_after']})"
    lines_after = lines_before - sum(1 for c in changes if c.get("new") is None) + sum(1 for c in changes if c.get("old") is None)
    ok, reason, counts = text_verdict(steps, lines_before, lines_after, cfg)
    if not ok:
        return False, reason
    what = [f"{v} {k}" for k, v in counts.items() if v and k != "other"]
    if counts["other"]:
        what.append(f"{counts['other']} other line{'s' if counts['other'] != 1 else ''}")
    if sync.get("applied"):
        what.append(f"timing {sync.get('offset')} s (by {', '.join(sync.get('basis') or [sync.get('reference') or '?'])})")
    return True, "Saved automatically: " + (", ".join(what) or "small fixes")


async def postcheck(fix_id: int) -> str | None:
    """After saving: the file on disk must be what was proposed and, if the timing moved, still fit
    the reference. Returns a problem, or None."""
    from . import subfix, syncsignal
    fx = await db.fetchone("SELECT * FROM subfix WHERE id=?", (fix_id,))
    target, proposal = Path(fx["target"]), Path(fx["path"])
    try:
        saved = subfix._cues(target)
    except Exception as e:  # noqa: BLE001
        return f"The saved file can't be read ({e})"
    if proposal.exists() and len(saved) != len(subfix._cues(proposal)):
        return "The saved file differs from the proposal"
    sync = next((s for s in json.loads(fx["steps"] or "[]") if s.get("tool") == "ffsubsync"), {})
    if not sync.get("applied"):
        return None
    sub = await db.fetchone("SELECT * FROM subtitle WHERE id=?", (fx["subtitle_id"],))
    signals, _ = await subfix._signals(sub, saved)    # the audio, if needed, is cached by now
    lead = next((s for s in signals if s["name"] == (sync.get("basis") or [None])[0]), None)
    if lead is None:
        return None                                             # the reference is gone: nothing to check against
    m = lead["m"]
    if not m.get("usable") or abs(m["offset"]) >= syncsignal.IN_SYNC_S or m["scale"] != 1.0:
        return f"After saving it is off by {m.get('offset')} s against the {lead['name']}"
    return None


async def candidates(limit: int, dry: bool = False) -> list[dict]:
    from . import subfix
    out = []
    rows = await db.fetchall(
        "SELECT DISTINCT s.item_id FROM subtitle s WHERE s.kind='external' AND s.status='ok' AND s.approved_at IS NULL")
    for r in rows:
        p = await subfix.plan_for_item(r["item_id"])
        for sub_id, info in p["roles"].items():
            if info["role"] != "winner":
                continue
            s = await db.fetchone("SELECT * FROM subtitle WHERE id=?", (sub_id,))
            if not s or s["kind"] != "external" or s["status"] != "ok" or s.get("approved_at"):
                continue
            done = await db.fetchone("SELECT 1 FROM subfix WHERE subtitle_id=? AND kind='fix' AND source_size IS ? AND source_mtime IS ? "
                                     "AND (message IS NULL OR message != 'Dry run')", (sub_id, s["size"], s["mtime"]))
            if dry and not done:
                done = await db.fetchone("SELECT 1 FROM subfix WHERE subtitle_id=? AND status='pending'", (sub_id,))
            # A saved fix changes the file, so the new version would come round again: skip a file
            # Curatarr itself wrote (an applied fix with that file's size).
            mine = await db.fetchone("SELECT 1 FROM subfix WHERE subtitle_id=? AND kind='fix' AND status='applied' AND result_size IS ?",
                                     (sub_id, s["size"]))
            if done or mine:
                continue
            out.append(s)
            if len(out) >= limit:
                return out
    return out


async def process_one(job, quiet, s: dict, cfg: dict, dry: bool = False) -> tuple[str, str]:
    """Clean & sync one subtitle the automatic way. Returns (verdict, reason):
    save | review | nothing | error | put_back. Used by the batch below and by Curate."""
    from . import subfix
    name = s["ref"]
    try:
        before = len(subfix._cues(Path((await subfix._source(s))[0])))
        await subfix.propose(quiet, s["id"])
    except Exception as e:  # noqa: BLE001
        await job.log("subtitles", f"Clean & sync failed for {name}: {e}", level="error", item_id=s["item_id"])
        return "error", str(e)[:200]
    row = await db.fetchone("SELECT * FROM subfix WHERE subtitle_id=? AND kind='fix' ORDER BY id DESC LIMIT 1", (s["id"],))
    fix = {**row, "steps": json.loads(row["steps"] or "[]"), "changes": json.loads(row["changes"] or "[]")}
    ok, reason = judge(fix, before, cfg)
    verdict = "nothing" if reason == "Nothing to change" else "save" if ok else "review"
    if dry:
        await db.execute("UPDATE subfix SET status='rejected', message='Dry run' WHERE id=?", (row["id"],))
        return verdict, reason
    await db.execute("UPDATE subfix SET auto=1, review=? WHERE id=?", (None if ok else reason, row["id"]))
    if verdict == "nothing":
        await db.execute("UPDATE subfix SET status='rejected' WHERE id=?", (row["id"],))
    elif ok:
        try:
            await subfix.apply(row["id"])
            problem = await postcheck(row["id"])
            if problem:
                await subfix.undo(row["id"])
                await db.execute("UPDATE subfix SET status='pending', review=? WHERE id=?", (f"Put back after saving: {problem}", row["id"]))
                await job.log("subtitles", f"{name}: put back after saving – {problem}", level="warning", item_id=s["item_id"])
                return "put_back", problem
            await db.execute("UPDATE subfix SET message=? WHERE id=?", (reason, row["id"]))
            await job.log("subtitles", f"{name}: {reason[0].lower()}{reason[1:]}", level="success", item_id=s["item_id"])
        except Exception as e:  # noqa: BLE001
            await job.log("subtitles", f"Could not save {name}: {e}", level="error", item_id=s["item_id"])
            return "error", str(e)[:200]
    else:
        await job.log("subtitles", f"{name}: proposal left for review – {reason}", item_id=s["item_id"])
    events.item_changed(s["item_id"])
    return verdict, reason


async def run(job: jobs.Job, dry: bool = False, limit: int | None = None) -> str:
    """One batch. dry: nothing is saved and no proposal is left behind; a report says what would happen."""
    cfg = await _settings()
    if not dry and (p := await paused()):
        return f"Paused since {p['at']}: {p['why']}. Resume it under Settings → Subtitle tools."
    todo = await candidates(int(limit or cfg["batch"]), dry=dry)
    await job.set_total(len(todo))
    saved = review = failed = checks = unchanged = 0
    reasons: dict[str, int] = {}
    report: list[dict] = []
    quiet = _Quiet(job)
    for k, s in enumerate(todo, 1):
        await job.checkpoint()
        name = s["ref"]
        quiet.where = f"{k}/{len(todo)} {name}"
        verdict, reason = await process_one(job, quiet, s, cfg, dry)
        report.append({"item_id": s["item_id"], "file": name, "verdict": verdict, "reason": reason})
        saved += verdict == "save"
        review += verdict == "review"
        unchanged += verdict == "nothing"
        failed += verdict == "error"
        checks += verdict == "put_back"
        if verdict == "review":
            key = re.sub(r"[-\d.]+", "N", reason)
            reasons[key] = reasons.get(key, 0) + 1
        await job.advance(message=name)
        if dry:
            continue
        # Circuit breaker: something is off (a tool update, a mount, a bad setting) when this happens.
        why = None
        if k >= BREAKER["after"] and review / k > BREAKER["review_share"]:
            why = f"{review} of {k} files needed a look"
        elif checks >= BREAKER["failed_checks"]:
            why = f"{checks} saved files failed the check afterwards and were put back"
        elif failed >= BREAKER["errors"]:
            why = f"{failed} files failed"
        if why:
            at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            await db.set_setting("subtitle_autofix_paused", {"at": at, "why": why})
            await job.log("subtitles", f"Automatic Clean & sync paused: {why}. Nothing more is saved until you resume it.", level="error")
            break
    counts = {"save": saved, "review": review, "nothing": unchanged, "failed": failed, "put_back": checks}
    if dry:
        await db.set_setting("subtitle_autofix_dryrun", {
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "files": len(todo), "counts": counts,
            "reasons": sorted(([r, n] for r, n in reasons.items()), key=lambda x: -x[1]), "items": report[:500]})
        return (f"Test run on {len(todo)} files: {saved} would be saved, {review} would need a look, "
                f"{unchanged} need nothing" + (f", {failed} failed" if failed else "") + " (nothing was saved)")
    return (f"Clean & sync: {saved} saved, {review} to review" + (f", {checks} put back" if checks else "")
            + (f", {failed} failed" if failed else "") + ("" if todo else " (nothing new)"))


async def saved_automatically(limit: int = 500) -> list[dict]:
    """Files the automation saved, newest first, that can still be undone."""
    rows = await db.fetchall(
        "SELECT f.id, f.item_id, f.created_at, f.message, s.ref, i.title, i.year FROM subfix f "
        "JOIN subtitle s ON s.id=f.subtitle_id JOIN item i ON i.id=f.item_id "
        "WHERE f.status='applied' AND f.auto=1 AND f.kind='fix' ORDER BY f.id DESC LIMIT ?", (limit,))
    return rows


async def undo_all(job: jobs.Job) -> str:
    from . import subfix
    rows = await saved_automatically(100000)
    await job.set_total(len(rows))
    done = failed = 0
    for r in rows:
        await job.checkpoint()
        try:
            await subfix.undo(r["id"])
            done += 1
        except Exception as e:  # noqa: BLE001
            failed += 1
            await job.log("subtitles", f"Could not undo {r['ref']}: {e}", level="error", item_id=r["item_id"])
        await job.advance(message=r["ref"])
    return f"Put back {done} original subtitle files" + (f", {failed} failed" if failed else "")


async def to_review() -> dict:
    """Open proposals, newest first, for the Subtitles page."""
    rows = await db.fetchall(
        "SELECT f.id, f.subtitle_id, f.item_id, f.created_at, f.review, f.auto, f.score_before, f.score_after, f.changes, f.steps, "
        "f.kind AS fix_kind, f.language AS target_language, "
        "s.ref, s.language, i.title, i.year, i.kind, i.season, i.episode, p.title AS show_title "
        "FROM subfix f JOIN subtitle s ON s.id=f.subtitle_id JOIN item i ON i.id=f.item_id LEFT JOIN item p ON p.id=i.parent_id "
        "WHERE f.status='pending' AND (f.message IS NULL OR f.message != 'Nothing to change') ORDER BY f.id DESC LIMIT 500")
    out = []
    for r in rows:
        steps = json.loads(r.pop("steps") or "[]")
        sync = next((s for s in steps if s.get("tool") == "ffsubsync"), {})
        out.append({**r, "changed": len(json.loads(r.pop("changes") or "[]")),
                    "timing": sync.get("offset") if sync.get("applied") else None})
    saved = await db.fetchone("SELECT count(*) AS n FROM subfix WHERE status='applied' AND auto=1 AND kind='fix'")
    return {"proposals": out, "auto_saved": saved["n"], "settings": await _settings(), "paused": await paused()}
