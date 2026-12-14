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
    for f in await muxarr.failures():
        item = f.get("item") or {}
        out.append({"id": item.get("id"), "name": _title(item) if item else f["file_name"], "file": f["file_name"],
                    "detail": f["error"] or "Failed in Muxarr (the reason is in Muxarr's log)", "at": f["at"],
                    "poster_id": item.get("id")})
    return out


async def overview(kind: str | None = None) -> dict:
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
    return {"counts": counts, "items": items[:500], "total": len(items), "paused": await subauto.paused()}
