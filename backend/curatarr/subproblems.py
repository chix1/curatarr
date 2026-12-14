"""Subtitle problems for the Fixes page: what the automations couldn't sort out on their own.

Each kind says what is wrong, and the page offers the step that helps (a Bazarr search, Clean & sync,
Muxarr again, or opening the title). Everything here is read from what Curatarr already knows; the
page itself changes nothing until you press a button.
"""
import json

from . import db

KINDS = ["muxarr_failed", "missing", "poor", "unreadable", "proposals", "extras", "embedded"]


async def _wanted() -> list[str]:
    return await db.get_setting("subtitle_languages") or ["sv", "en"]


def _title(r: dict) -> str:
    if r.get("kind") == "episode":
        return f"{r.get('show_title') or ''} · S{(r.get('season') or 0):02d}E{(r.get('episode') or 0):02d} {r.get('title') or ''}"
    return f"{r.get('title') or ''}{f' ({r['year']})' if r.get('year') else ''}"


ITEM_SQL = ("SELECT i.id, i.title, i.year, i.kind, i.season, i.episode, p.title AS show_title, "
            "COALESCE(i.plex_thumb, p.plex_thumb) AS thumb, COALESCE(p.id, i.id) AS poster_id "
            "FROM item i LEFT JOIN item p ON p.id=i.parent_id")


async def missing() -> list[dict]:
    """Movies and episodes with a video file but no subtitle at all in a wanted language."""
    wanted = await _wanted()
    rows = await db.fetchall(
        ITEM_SQL + " WHERE i.kind IN ('movie','episode') AND EXISTS (SELECT 1 FROM media_file mf WHERE mf.item_id=i.id) "
        "AND NOT EXISTS (SELECT 1 FROM final_lock fl WHERE fl.item_id=i.id)")
    have = {}
    for r in await db.fetchall("SELECT DISTINCT item_id, language FROM subtitle WHERE language IS NOT NULL AND status != 'missing'"):
        have.setdefault(r["item_id"], set()).add(r["language"])
    out = []
    for r in rows:
        gone = [l for l in wanted if l not in have.get(r["id"], set())]
        if gone:
            out.append({**r, "name": _title(r), "languages": gone,
                        "detail": "No " + " or ".join(l.upper() for l in gone) + " subtitle"})
    return out


async def poor() -> list[dict]:
    """A wanted language whose best subtitle scores below 75 and none of its subtitles is approved."""
    wanted = await _wanted()
    marks = ",".join("?" * len(wanted))
    rows = await db.fetchall(
        f"SELECT s.item_id, s.language, max(s.score) AS best, sum(s.approved_at IS NOT NULL) AS approved "
        f"FROM subtitle s WHERE s.status='ok' AND s.language IN ({marks}) GROUP BY s.item_id, s.language "
        f"HAVING best < 75 AND approved = 0", tuple(wanted))
    out = []
    for g in rows:
        best = await db.fetchone("SELECT id, ref, kind, score FROM subtitle WHERE item_id=? AND language=? AND status='ok' "
                                 "ORDER BY score DESC LIMIT 1", (g["item_id"], g["language"]))
        item = await db.fetchone(ITEM_SQL + " WHERE i.id=?", (g["item_id"],))
        if item and best:
            issues = await db.fetchone("SELECT issues FROM subtitle WHERE id=?", (best["id"],))
            codes = [i["code"] for i in json.loads(issues["issues"] or "[]") if i.get("severity") != "info"]
            from .subtitles import ISSUE_LABELS
            out.append({**item, "name": _title(item), "languages": [g["language"]], "subtitle_id": best["id"],
                        "score": best["score"], "file": best["ref"] if best["kind"] == "external" else f"embedded track {int(best['ref']) + 1}",
                        "detail": f"{g['language'].upper()} scores {best['score']}" + (f": {', '.join(ISSUE_LABELS.get(c, c) for c in codes)}" if codes else "")})
    out.sort(key=lambda r: r["score"] or 0)
    return out


async def unreadable() -> list[dict]:
    rows = await db.fetchall("SELECT s.id AS subtitle_id, s.item_id, s.ref, s.kind, s.language, s.error FROM subtitle s WHERE s.status='error'")
    out = []
    for r in rows:
        item = await db.fetchone(ITEM_SQL + " WHERE i.id=?", (r["item_id"],))
        if item:
            out.append({**item, "name": _title(item), "subtitle_id": r["subtitle_id"], "languages": [r["language"]] if r["language"] else [],
                        "file": r["ref"] if r["kind"] == "external" else f"embedded track {int(r['ref']) + 1}",
                        "detail": r["error"] or "Couldn't be read"})
    return out


async def muxarr_failed() -> list[dict]:
    from . import muxarr
    out = []
    from .damaged import is_damage
    for f in await muxarr.failures():
        if is_damage(f.get("error")):
            continue                  # damaged files have their own list under Fixes
        item = f.get("item") or {}
        out.append({"id": item.get("id"), "name": _title(item) if item else f["file_name"], "file": f["file_name"],
                    "detail": f["error"] or "Failed in Muxarr (the reason is in Muxarr's log)", "at": f["at"],
                    "poster_id": item.get("id")})
    return out


async def overview(kind: str | None = None, lang: str | None = None) -> dict:
    from . import subauto, subclean, subembed
    counts = {}
    items: list = []
    mf = await muxarr_failed()
    counts["muxarr_failed"] = len(mf)
    mi = await missing()
    counts["missing"] = len(mi)
    po = await poor()
    counts["poor"] = len(po)
    un = await unreadable()
    counts["unreadable"] = len(un)
    pr = (await subauto.to_review())["proposals"]
    counts["proposals"] = len(pr)
    ex = await subclean.overview()
    counts["extras"] = ex["ready"] + ex["waiting"]
    em = await subembed.overview()
    counts["embedded"] = sum(len(t["files"]) for t in em["titles"])
    if kind == "muxarr_failed":
        items = mf
    elif kind == "missing":
        items = mi
    elif kind == "poor":
        items = po
    elif kind == "unreadable":
        items = un
    elif kind == "proposals":
        items = [{"id": p["item_id"], "poster_id": p["item_id"], "name": _title({**p, "kind": p["kind"]}), "file": p["ref"],
                  "subtitle_id": p["subtitle_id"], "detail": (f"Translation to {(p.get('target_language') or '').upper()}"
                  if p.get("fix_kind") == "translation" else p.get("review") or "Made by hand")} for p in pr]
    elif kind == "extras":
        items = [{"id": t["id"], "poster_id": t["id"], "name": _title(t),
                  "detail": ", ".join(f"{(f['language'] or '??').upper()} {f['reason'].lower()}" + ("" if f["ready"] else f" ({f['why_not'].lower()})")
                                      for f in t["files"])} for t in ex["titles"]]
    elif kind == "embedded":
        items = [{"id": t["id"], "poster_id": t["id"], "name": _title(t),
                  "detail": "; ".join(f"{f['file']}: " + ", ".join(x["language"].upper() for x in f["tracks"])
                                      + ("" if f["ready"] else f" ({f['why_not'].lower()})") for f in t["files"])} for t in em["titles"]]
    if lang and kind in ("missing", "poor"):
        items = [r for r in items if lang in (r.get("languages") or [])]
        items = [{**r, "languages": [lang], **({"detail": f"No {lang.upper()} subtitle"} if kind == "missing" else {})} for r in items]
    return {"counts": counts, "items": items[:500], "total": len(items), "paused": await subauto.paused(), "lang": lang}


class _Quiet:
    def __init__(self, job):
        self._job = job
        self.id = job.id
        self.stop_requested = False

    async def set_total(self, *a, **k): pass
    async def advance(self, *a, **k): await self._job.checkpoint()
    async def message(self, *a, **k): pass
    async def checkpoint(self): await self._job.checkpoint()
    async def log(self, *a, **k): await self._job.log(*a, **k)


async def bazarr_all(job, kind: str, lang: str | None = None) -> str:
    """Let Bazarr search for every title in the Language missing or Poor subtitle list.
    For a poor subtitle the current file is copied aside first; if Bazarr's new one scores lower
    than before, the old one is put back. Bazarr's own minimum score decides whether anything
    is downloaded at all."""
    import shutil
    from pathlib import Path
    from . import bazarr, subfix, subtitles
    rows = (await overview(kind, lang))["items"]
    pairs = [(r["id"], l) for r in rows if r.get("id") for l in (r.get("languages") or [])]
    await job.set_total(len(pairs))
    got = kept_old = none = failed = 0
    backup_dir = subfix._config() / "backup" / "bazarr"
    backup_dir.mkdir(parents=True, exist_ok=True)
    for item_id, l in pairs:
        await job.checkpoint()
        item = await db.fetchone(ITEM_SQL + " WHERE i.id=?", (item_id,))
        name = _title(item) if item else str(item_id)
        await job.message(f"{name} – asking Bazarr for {l.upper()}")
        before = await db.fetchone("SELECT * FROM subtitle WHERE item_id=? AND language=? AND status='ok' ORDER BY score DESC LIMIT 1",
                                   (item_id, l))
        saved = None
        try:
            if before and before["kind"] == "external":
                src, _ = await subfix._source(before)
                saved = backup_dir / f"{before['id']}-{Path(src).name}"
                shutil.copy2(src, saved)
            res = await bazarr.auto_search(item_id, l)
        except Exception as e:  # noqa: BLE001
            failed += 1
            await job.log("bazarr", f"{name}: {e}", level="warning", item_id=item_id)
            await job.advance(message=name)
            continue
        if not res.get("replaced"):
            if saved:
                saved.unlink(missing_ok=True)       # nothing changed: no copy needed
            none += 1
            await job.advance(message=name)
            continue
        await subtitles.analyse(_Quiet(job), item_id=item_id)
        after = await db.fetchone("SELECT * FROM subtitle WHERE item_id=? AND language=? AND status='ok' ORDER BY score DESC LIMIT 1",
                                  (item_id, l))
        if before and saved and after and (after["score"] or 0) < (before["score"] or 0):
            src, _ = await subfix._source(before)
            shutil.copy2(saved, src)
            await subtitles.analyse(_Quiet(job), item_id=item_id)
            kept_old += 1
            await job.log("bazarr", f"{name}: Bazarr's new {l.upper()} subtitle scored {after['score']}, lower than "
                          f"the old {before['score']}; the old one is back", level="warning", item_id=item_id)
        else:
            got += 1
            await job.log("bazarr", f"{name}: new {l.upper()} subtitle from Bazarr"
                          + (f" ({before['score']} → {after['score']})" if before and after else ""), level="success", item_id=item_id)
        await job.advance(message=name)
    return (f"Bazarr: {got} better subtitles, {none} with nothing above Bazarr's minimum score"
            + (f", {kept_old} kept the old one" if kept_old else "") + (f", {failed} failed" if failed else ""))
