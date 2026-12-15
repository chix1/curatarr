"""Fixes: one list of the titles that need you, each with all its problems and what to do about them.

Everything Curatarr can do on its own it does (Curate); this list is what's left. It gathers what
the other parts know about a title — Plex matching, damaged files, subtitles, proposals, colour,
Curate's stops — so you look in one place, not five. Each problem says what's wrong and offers the
action that fixes it right on the row, or opens the tab where it's fixed.

An action is {"label", "post": url, "body"?} (done on the row) or {"label", "to": url} (opens a page).
"""
from __future__ import annotations

import asyncio
import time

from . import db

GROUPS = {"match": "Plex match", "file": "File", "subtitles": "Subtitles", "picture": "Picture and sound",
          "replace": "Worth replacing", "size": "Smaller files", "curate": "Curate"}
SEVERITY = {"error": 0, "warning": 1, "info": 2}

_cache: dict = {"at": 0.0, "data": None}
_lock = asyncio.Lock()


def _item_link(item_id: int, tab: str | None = None) -> str:
    return f"/item/{item_id}" + (f"?tab={tab}" if tab else "")


class _Rows:
    def __init__(self):
        self.rows: dict[str, dict] = {}

    def add(self, key: str, base: dict, problem: dict):
        r = self.rows.setdefault(key, {**base, "problems": []})
        for k, v in base.items():
            if r.get(k) is None and v is not None:
                r[k] = v
        if not any(p["code"] == problem["code"] and p.get("detail") == problem.get("detail") for p in r["problems"]):
            r["problems"].append(problem)


async def _base(item_id: int) -> dict | None:
    from .subproblems import ITEM_SQL, _title
    it = await db.fetchone(ITEM_SQL + " WHERE i.id=?", (item_id,))
    if not it:
        return None
    base = {"item_id": item_id, "poster_id": it["poster_id"], "name": _title(it), "kind": it["kind"]}
    if it["kind"] == "episode":
        base.update(show_id=it["poster_id"], show_title=it.get("show_title"),
                    episode=f"S{(it.get('season') or 0):02d}E{(it.get('episode') or 0):02d}")
    return base


def _fold_episodes(rows: list[dict]) -> list[dict]:
    """A series is one row: problems shared by several episodes become one line with the count."""
    out, shows = [], {}
    for r in rows:
        if r.get("kind") != "episode" or not r.get("show_id"):
            out.append(r)
            continue
        show = shows.get(r["show_id"])
        if not show:
            show = shows[r["show_id"]] = {"item_id": r["show_id"], "poster_id": r["show_id"], "name": r.get("show_title") or r["name"],
                                          "kind": "show", "problems": [], "_by": {}}
            out.append(show)
        for p in r["problems"]:
            key = (p["code"].split(":")[0] + ":" + p["code"].split(":")[1] if ":" in p["code"] else p["code"], p["label"])
            show["_by"].setdefault(key, []).append((r, p))
    for show in shows.values():
        for (_, label), hits in show["_by"].items():
            r, p = hits[0]
            if len(hits) == 1:
                show["problems"].append({**p, "detail": f"{r['episode']}: {p['detail']}" if p.get("detail") else r["episode"]})
                continue
            eps = sorted(h[0]["episode"] for h in hits)
            show["problems"].append({**p, "code": p["code"] + ":many", "label": f"{label} · {len(hits)} episodes",
                                     "detail": ", ".join(eps[:12]) + (f" and {len(eps) - 12} more" if len(eps) > 12 else ""),
                                     "actions": [{"label": "Episodes", "to": _item_link(show["item_id"])}]})
        show.pop("_by")
    return out


async def collect() -> dict:
    from . import curate, damaged, fixes, subproblems, unmatched
    out = _Rows()

    # --- Plex matching
    for kind in ("movie", "show"):
        arr = "Radarr" if kind == "movie" else "Sonarr"
        ignored = {r["key"] for r in await db.fetchall("SELECT key FROM unmatched_ignore")}
        for f in await unmatched.compute(kind):
            cat = f["category"]
            if f["key"] in ignored or cat == "not_in_arr":
                continue
            label = next((c[2] for c in unmatched.CATEGORIES if c[0] == cat), cat).replace("{arr}", arr)
            sev = next((c[1] for c in unmatched.CATEGORIES if c[0] == cat), "info")
            p, a = f.get("plex"), f.get("arr")
            actions = []
            if p and a and cat in ("wrong_match", "plex_unmatched", "merged"):
                actions.append({"label": f"Match to {arr}", "post": f"/items/{p['id']}/match-arr",
                                "body": {"tmdb": a["tmdb"], "imdb": a["imdb"], "tvdb": a["tvdb"], "title": a["title"], "year": a["year"]}})
            if p:
                actions.append({"label": "Open", "to": _item_link(p["id"])})
            actions.append({"label": "Ignore", "post": "/unmatched/ignore", "body": {"key": f["key"], "ignored": True}})
            detail = f.get("reason") or (f"{arr} has “{a['title']}” ({a.get('year') or '?'})" if a and p and a["title"] != p["title"] else None)
            problem = {"code": f"match:{cat}", "group": "match", "severity": sev, "label": label, "detail": detail, "actions": actions}
            if p:
                base = await _base(p["id"]) or {"item_id": p["id"], "poster_id": p["id"], "name": p["title"], "kind": kind}
                out.add(f"i{p['id']}", base, problem)
            elif a:
                out.add(f"n{a['title']}{a.get('year')}", {"item_id": None, "poster_id": None, "kind": kind,
                                                       "name": f"{a['title']}" + (f" ({a['year']})" if a.get("year") else "")}, problem)

    # --- Damaged files
    for r in (await damaged.overview())["items"]:
        if not r["item_id"] or r["status"] in ("replaced",):
            continue
        base = await _base(r["item_id"])
        if not base:
            continue
        if r["status"] == "grabbed":
            out.add(f"i{r['item_id']}", base, {"code": "file:replacing", "group": "file", "severity": "info",
                                                "label": "Replacement downloading", "detail": r.get("release"), "actions": []})
            continue
        label = {"damaged": "Damaged file", "failed": "Replacing failed", "no_release": "Damaged, no replacement found"}[r["status"]]
        out.add(f"i{r['item_id']}", base, {
            "code": "file:damaged", "group": "file", "severity": "error", "label": label,
            "detail": r.get("note") or r.get("error"),
            "actions": [{"label": "Replace" if r["status"] != "no_release" else "Search again", "post": "/fixes/damaged/replace",
                         "body": {"names": [r["file_name"]]}},
                        {"label": "Pick a release", "to": _item_link(r["item_id"], "replace")},
                        {"label": "Not damaged", "post": "/fixes/damaged/dismiss", "body": {"file_name": r["file_name"]}}]})

    # --- Subtitles
    wanted = await subproblems._wanted()
    for r in await subproblems.missing():
        base = await _base(r["id"])
        if not base:
            continue
        for lang in r.get("languages") or []:
            acts = [{"label": f"Search Bazarr for {lang.upper()}", "post": f"/items/{r['id']}/bazarr/search", "body": {"language": lang}}]
            if lang == "sv" and "en" in wanted and "en" not in (r.get("languages") or []):
                acts.append({"label": "Translate from English", "to": _item_link(r["id"], "subtitles")})
            acts.append({"label": "Subtitles", "to": _item_link(r["id"], "subtitles")})
            out.add(f"i{r['id']}", base, {"code": f"subs:missing:{lang}", "group": "subtitles", "severity": "error",
                                          "label": f"No {lang.upper()} subtitle", "detail": None, "actions": acts})
    for r in await subproblems.poor():
        base = await _base(r["id"])
        if not base:
            continue
        acts = [{"label": f"Search Bazarr for {l.upper()}", "post": f"/items/{r['id']}/bazarr/search", "body": {"language": l}}
                for l in (r.get("languages") or [])]
        acts.append({"label": "Subtitles", "to": _item_link(r["id"], "subtitles")})
        out.add(f"i{r['id']}", base, {"code": "subs:poor", "group": "subtitles", "severity": "warning",
                                      "label": "Poor subtitle", "detail": r.get("detail"), "actions": acts})
    for r in await subproblems.unreadable():
        base = await _base(r["id"])
        if base:
            out.add(f"i{r['id']}", base, {"code": "subs:unreadable", "group": "subtitles", "severity": "warning",
                                          "label": "Subtitle can't be read", "detail": r.get("detail"),
                                          "actions": [{"label": "Subtitles", "to": _item_link(r["id"], "subtitles")}]})
    from . import subauto
    for p in (await subauto.to_review())["proposals"]:
        base = await _base(p["item_id"])
        if not base:
            continue
        translation = p.get("fix_kind") == "translation"
        out.add(f"i{p['item_id']}", base, {
            "code": "subs:proposal", "group": "subtitles", "severity": "warning",
            "label": "Translation to look at" if translation else "Subtitle proposal to look at",
            "detail": f"{p['ref']}: " + ((f"to {(p.get('target_language') or '').upper()}") if translation else (p.get("review") or "made by hand")),
            "actions": [{"label": "Look at it", "to": _item_link(p["item_id"], "subtitles")},
                        {"label": "Save", "post": f"/subfix/{p['id']}/apply"},
                        {"label": "Discard", "post": f"/subfix/{p['id']}/reject"}]})
    for r in await subproblems.muxarr_failed():
        base = await _base(r["id"]) if r.get("id") else None
        if base:
            out.add(f"i{r['id']}", base, {"code": "file:muxarr", "group": "file", "severity": "warning",
                                          "label": "Muxarr couldn't process it", "detail": r.get("detail"),
                                          "actions": [{"label": "Subtitles and tracks", "to": _item_link(r["id"], "subtitles")}]})

    # --- Picture (colour info that can't be fixed on its own)
    for f in await fixes._files():
        c = fixes.classify_color(f)
        if not c or c["status"] not in ("unsupported", "review", "remux"):
            continue
        base = await _base(f["item_id"])
        if not base:
            continue
        acts = [{"label": "Media info", "to": _item_link(f["item_id"], "files")}]
        if c["status"] == "remux":
            acts.insert(0, {"label": "Remux now", "post": "/fixes/color/remux", "body": {"file_ids": [f["id"]]}})
        out.add(f"i{f['item_id']}", base, {"code": f"picture:colour:{c['status']}", "group": "picture",
                                           "severity": "info" if c["status"] == "remux" else "warning",
                                           "label": "Colour info missing" + (" (Curate remuxes it at night)" if c["status"] == "remux" else ""),
                                           "detail": c["reason"], "actions": acts})

    # --- Track and quality findings (written by Curate's checks)
    for r in await db.fetchall("SELECT * FROM title_finding WHERE dismissed=0"):
        base = await _base(r["item_id"])
        if base:
            import json
            out.add(f"i{r['item_id']}", base, {"code": r["code"], "group": r["grp"], "severity": r["severity"], "label": r["label"],
                                               "detail": r["detail"], "actions": json.loads(r["actions"] or "[]") + [
                                                   {"label": "Not a problem", "post": "/fixes/findings/dismiss", "body": {"id": r["id"]}}]})

    # --- Where Curate stopped, when nothing above already explains it
    ov = await curate.overview()
    for n in ov["needs_you"]:
        key = f"i{n['id']}"
        group = {"identify": "match", "inspect": "file", "subtitles": "subtitles", "tracks": "file", "picture": "picture"}.get(n["stage"], "curate")
        if key in out.rows and any(p["group"] == group for p in out.rows[key]["problems"]) and n["status"] != "failed":
            continue
        base = await _base(n["id"])
        if base:
            out.add(key, base, {"code": f"curate:{n['stage']}", "group": group if n["status"] != "failed" else "curate",
                                "severity": "error" if n["status"] == "failed" else "warning",
                                "label": f"Curate stopped at {curate.LABELS[n['stage']].lower()}" if n["status"] != "failed" else
                                f"Curate failed at {curate.LABELS[n['stage']].lower()}",
                                "detail": n["note"], "actions": [{"label": "Try again", "post": f"/curate/items/{n['id']}/retry"},
                                                                 {"label": "Open", "to": _item_link(n["id"])}]})

    # Approved and locked: nothing to replace there, so its "worth replacing" findings aren't shown.
    from . import locks
    locked = await locks.locked_set()
    for r in out.rows.values():
        if r.get("item_id") in locked:
            r["problems"] = [p for p in r["problems"] if p["group"] != "replace"]
    rows = _fold_episodes([r for r in out.rows.values() if r["problems"]])
    for r in rows:
        r["problems"].sort(key=lambda p: (SEVERITY.get(p["severity"], 3), p["group"]))
        r["worst"] = min((SEVERITY.get(p["severity"], 3) for p in r["problems"]), default=3)
    rows.sort(key=lambda r: (r["worst"], -len(r["problems"]), r["name"]))
    counts = {g: sum(1 for r in rows if any(p["group"] == g for p in r["problems"])) for g in GROUPS}
    return {"rows": rows, "counts": counts, "groups": GROUPS, "total": len(rows)}


async def overview(fresh: bool = False) -> dict:
    """The list, kept for half a minute so the page stays quick on a big library."""
    async with _lock:
        if fresh or not _cache["data"] or time.monotonic() - _cache["at"] > 30:
            _cache["data"] = await collect()
            _cache["at"] = time.monotonic()
        return _cache["data"]


def invalidate():
    _cache["at"] = 0.0


FINDINGS_SCHEMA = """
CREATE TABLE IF NOT EXISTS title_finding (
    id         INTEGER PRIMARY KEY,
    item_id    INTEGER NOT NULL,
    code       TEXT NOT NULL,
    grp        TEXT NOT NULL,
    severity   TEXT NOT NULL,
    label      TEXT NOT NULL,
    detail     TEXT,
    actions    TEXT,
    version    TEXT,
    dismissed  INTEGER NOT NULL DEFAULT 0,
    found_at   TEXT,
    UNIQUE (item_id, code)
);
"""


async def set_findings(item_id: int, findings: list[dict], version: str):
    """Replace a title's findings of one source. A finding you dismissed stays dismissed for that
    version of the file."""
    import json
    from datetime import datetime, timezone
    codes = [f["code"] for f in findings]
    old = {r["code"]: r for r in await db.fetchall("SELECT * FROM title_finding WHERE item_id=?", (item_id,))}
    prefix = {c.split(":")[0] for c in codes} | {"tracks", "quality"}
    for code, r in old.items():
        if code.split(":")[0] in prefix and code not in codes:
            await db.execute("DELETE FROM title_finding WHERE id=?", (r["id"],))
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for f in findings:
        o = old.get(f["code"])
        dismissed = 1 if o and o["dismissed"] and o["version"] == version else 0
        await db.execute(
            "INSERT INTO title_finding (item_id, code, grp, severity, label, detail, actions, version, dismissed, found_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(item_id, code) DO UPDATE SET grp=excluded.grp, severity=excluded.severity, "
            "label=excluded.label, detail=excluded.detail, actions=excluded.actions, version=excluded.version, dismissed=excluded.dismissed",
            (item_id, f["code"], f["group"], f["severity"], f["label"], f.get("detail"), json.dumps(f.get("actions") or []),
             version, dismissed, now))
    invalidate()


async def put_finding(item_id: int, f: dict):
    """Add or update one finding, leaving the title's others alone."""
    import json
    from datetime import datetime, timezone
    await db.execute(
        "INSERT INTO title_finding (item_id, code, grp, severity, label, detail, actions, dismissed, found_at) VALUES (?,?,?,?,?,?,?,0,?) "
        "ON CONFLICT(item_id, code) DO UPDATE SET grp=excluded.grp, severity=excluded.severity, label=excluded.label, "
        "detail=excluded.detail, actions=excluded.actions, dismissed=0",
        (item_id, f["code"], f["group"], f["severity"], f["label"], f.get("detail"), json.dumps(f.get("actions") or []),
         datetime.now(timezone.utc).isoformat(timespec="seconds")))
    invalidate()


async def drop_finding(item_id: int, code: str):
    await db.execute("DELETE FROM title_finding WHERE item_id=? AND code=?", (item_id, code))
    invalidate()
