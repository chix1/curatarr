"""Clean & sync on its own: the same tools as the button, saved only when the result is clearly safe.

Which subtitles: for each title and language, the one that stays (subfix.plan's winner), when it is
an external file, has been read, and is not approved. A subtitle is processed once per version of
the file: a proposal you discarded is not made again until the file changes.

Saved automatically only when every check passes, otherwise left as a proposal to look at:
- every tool ran without an error
- the score did not go down
- at most a small share of the lines changed and only a few were removed (a file full of
  hearing-impaired cues is left for you, since much of the text goes)
- timing was moved only against an embedded subtitle of the same file, by at most a few seconds,
  and a framerate change only between the usual framerates (23.976, 24, 25)
Saving keeps the original in /config/backup, so Undo works as for the button.
"""
import json
from pathlib import Path

from . import db, events, jobs

# 23.976 / 24 / 25 and back: what a subtitle made for another release usually needs.
FRAMERATE_SCALES = [1.0, 24 / 23.976, 23.976 / 24, 25 / 24, 24 / 25, 25 / 23.976, 23.976 / 25]

DEFAULTS = {"max_changed_pct": 10, "max_removed_pct": 3, "max_offset_s": 5.0, "batch": 200}


class _Quiet:
    """Passes a batch job to propose() without each subtitle resetting the batch's progress."""
    def __init__(self, job: jobs.Job):
        self._job = job
        self.id = job.id

    async def set_total(self, *_a, **_k):
        pass

    async def advance(self, *_a, **_k):
        pass

    async def message(self, *_a, **_k):
        pass

    async def checkpoint(self):
        await self._job.checkpoint()

    async def log(self, *a, **k):
        await self._job.log(*a, **k)


async def _settings() -> dict:
    s = await db.get_setting("subtitle_autofix") or {}
    return {**DEFAULTS, **{k: v for k, v in s.items() if k in DEFAULTS}}


def judge(fix: dict, lines_before: int, cfg: dict) -> tuple[bool, str]:
    """(save?, reason). fix is a subfix row with steps and changes decoded."""
    steps, changes = fix["steps"], fix["changes"]
    for st in steps:
        if st.get("error"):
            return False, f"{st['tool']} failed"
    if fix.get("message") == "Nothing to change":
        return False, "Nothing to change"
    sync = next((s for s in steps if s.get("tool") == "ffsubsync"), {})
    if sync.get("applied"):
        if not sync.get("trusted"):
            return False, "Timing would be moved against another external file"
        if abs(sync.get("offset") or 0) > cfg["max_offset_s"]:
            return False, f"Timing would move {sync.get('offset')} s, more than {cfg['max_offset_s']} s"
        scale = sync.get("scale") or 1
        if not any(abs(scale - f) < 0.0015 for f in FRAMERATE_SCALES):
            return False, f"Unusual framerate change (×{scale})"
    elif sync.get("note", "").startswith("Differs"):
        return False, "Timing differs from the other subtitle"
    parts = next((s for s in steps if s.get("tool") == "alass"), {})
    if parts.get("applied"):
        return False, f"Timing would be fixed in {len(parts.get('sections') or [])} parts; check a few places in the lab"
    if fix.get("score_before") is not None and fix.get("score_after") is not None and fix["score_after"] < fix["score_before"]:
        return False, f"Score would go down ({fix['score_before']} → {fix['score_after']})"
    n = max(lines_before, 1)
    removed = sum(1 for c in changes if c.get("new") is None)
    edited = sum(1 for c in changes if c.get("old") is not None and c.get("new") is not None)
    if removed / n * 100 > cfg["max_removed_pct"] and removed > 2:
        return False, f"{removed} lines would be removed ({removed / n * 100:.0f}%)"
    if (edited + removed) / n * 100 > cfg["max_changed_pct"]:
        return False, f"{edited + removed} lines would change ({(edited + removed) / n * 100:.0f}%)"
    what = []
    if edited or removed:
        what.append(f"{edited + removed} line{'s' if edited + removed != 1 else ''}")
    if sync.get("applied"):
        what.append(f"timing {sync.get('offset')} s")
    return True, "Saved automatically: " + ", ".join(what)


async def candidates(limit: int) -> list[dict]:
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
            done = await db.fetchone("SELECT 1 FROM subfix WHERE subtitle_id=? AND kind='fix' AND source_size IS ? AND source_mtime IS ?",
                                     (sub_id, s["size"], s["mtime"]))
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


async def run(job: jobs.Job) -> str:
    from . import subfix
    cfg = await _settings()
    todo = await candidates(int(cfg["batch"]))
    await job.set_total(len(todo))
    saved = review = failed = 0
    quiet = _Quiet(job)
    for s in todo:
        await job.checkpoint()
        name = s["ref"]
        try:
            before = len(subfix._cues(Path((await subfix._source(s))[0])))
            await subfix.propose(quiet, s["id"])
        except Exception as e:  # noqa: BLE001
            failed += 1
            await job.log("subtitles", f"Clean & sync failed for {name}: {e}", level="error", item_id=s["item_id"])
            await job.advance(message=name)
            continue
        row = await db.fetchone("SELECT * FROM subfix WHERE subtitle_id=? AND kind='fix' ORDER BY id DESC LIMIT 1", (s["id"],))
        fix = {**row, "steps": json.loads(row["steps"] or "[]"), "changes": json.loads(row["changes"] or "[]")}
        ok, reason = judge(fix, before, cfg)
        await db.execute("UPDATE subfix SET auto=1, review=? WHERE id=?", (None if ok else reason, row["id"]))
        if reason == "Nothing to change":
            await db.execute("UPDATE subfix SET status='rejected' WHERE id=?", (row["id"],))
        elif ok:
            try:
                await subfix.apply(row["id"])
                await db.execute("UPDATE subfix SET message=? WHERE id=?", (reason, row["id"]))
                saved += 1
                await job.log("subtitles", f"{name}: {reason[0].lower()}{reason[1:]}", level="success", item_id=s["item_id"])
            except Exception as e:  # noqa: BLE001
                failed += 1
                await job.log("subtitles", f"Could not save {name}: {e}", level="error", item_id=s["item_id"])
        else:
            review += 1
            await job.log("subtitles", f"{name}: proposal left for review – {reason}", item_id=s["item_id"])
        events.item_changed(s["item_id"])
        await job.advance(message=name)
    return (f"Clean & sync: {saved} saved, {review} to review" + (f", {failed} failed" if failed else "")
            + ("" if todo else " (nothing new)"))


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
    return {"proposals": out, "auto_saved": saved["n"], "settings": await _settings()}
