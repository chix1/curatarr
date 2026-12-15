"""Clean-up rules: find movies and series you don't want any more, and remove them through Radarr/Sonarr.

Modelled on Maintainerr (rule groups, a waiting period with a "leaving soon" collection in Plex, an
action taken by the *arr, list exclusions, per-title exclusions):

- A rule group is for movies or for series. It holds sections; each section holds conditions.
  Within a section, AND binds before OR ("a AND b OR c" is "(a AND b) OR c"); sections combine the
  same way. A condition compares one field of a title (Plex, Radarr/Sonarr or Curatarr's own) with a
  value. A field a title doesn't have never matches a comparison, only "has no value".
- A run puts every title that matches into the group's queue with the date it first matched, and
  takes out titles that no longer match. Titles you chose to keep, and (unless turned off) titles
  locked as final, are never queued.
- After the waiting period the group's action is carried out by Radarr or Sonarr, at most a set
  number per run: delete (with the files), unmonitor, or unmonitor and delete the files; optionally
  adding the title to the import list exclusions so lists don't add it again. A title that isn't in
  Radarr/Sonarr is never deleted. "Do nothing" just shows the queue.
- The queue can be a collection in Plex ("Leaving soon"), shown on the home screen.
- Every action is recorded in the history, with what it freed.
"""
import json
import re
from datetime import datetime, timedelta, timezone

from . import db, events, jobs, library
from .clients import ServiceError, client_for

SCHEMA = """
CREATE TABLE IF NOT EXISTS cleanup_rule (
    id               INTEGER PRIMARY KEY,
    name             TEXT NOT NULL,
    kind             TEXT NOT NULL,              -- movie | show
    enabled          INTEGER NOT NULL DEFAULT 1,
    sections         TEXT NOT NULL DEFAULT '[]',
    action           TEXT NOT NULL DEFAULT 'nothing',   -- nothing | unmonitor | unmonitor_delete_files | delete
    list_exclusion   INTEGER NOT NULL DEFAULT 1,
    days             INTEGER NOT NULL DEFAULT 30,      -- waiting period before the action
    max_per_run      INTEGER NOT NULL DEFAULT 25,
    protect_final    INTEGER NOT NULL DEFAULT 1,
    plex_collection  INTEGER NOT NULL DEFAULT 0,
    collection_title TEXT,
    collection_home  INTEGER NOT NULL DEFAULT 1,
    plex_collection_id TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    last_run         TEXT,
    last_result      TEXT
);
CREATE TABLE IF NOT EXISTS cleanup_queue (
    rule_id     INTEGER NOT NULL REFERENCES cleanup_rule(id) ON DELETE CASCADE,
    item_id     INTEGER NOT NULL,
    matched_at  TEXT NOT NULL,
    reasons     TEXT,
    size        INTEGER,
    PRIMARY KEY (rule_id, item_id)
);
CREATE TABLE IF NOT EXISTS cleanup_keep (
    item_id   INTEGER NOT NULL,
    rule_id   INTEGER,                         -- null: kept from every rule
    title     TEXT,
    note      TEXT,
    at        TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS cleanup_keep_u ON cleanup_keep(item_id, coalesce(rule_id, 0));
CREATE TABLE IF NOT EXISTS cleanup_history (
    id          INTEGER PRIMARY KEY,
    at          TEXT NOT NULL,
    rule_id     INTEGER,
    rule_name   TEXT,
    item_id     INTEGER,
    title       TEXT,
    year        INTEGER,
    kind        TEXT,
    action      TEXT,
    list_exclusion INTEGER,
    size        INTEGER,
    ok          INTEGER NOT NULL,
    detail      TEXT,
    by          TEXT                           -- rule | you
);
"""

ACTIONS = {
    "nothing": "Do nothing (only list them)",
    "unmonitor": "Unmonitor, keep the files",
    "unmonitor_delete_files": "Unmonitor and delete the files",
    "delete": "Delete from Radarr/Sonarr with the files",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def _date(v) -> datetime | None:
    """Plex epoch seconds, ISO strings from Radarr/Sonarr/Plex, or a date like 1958-04-02."""
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v, timezone.utc)
    try:
        s = str(v).replace("Z", "+00:00")
        d = datetime.fromisoformat(s if "T" in s or ":" in s else s + "T00:00:00+00:00")
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


# ---------------------------------------------------------------- fields

def _r(ctx, src, part="value"):
    return ((ctx["arr"].get("ratings") or {}).get(src) or {}).get(part)


def _num(v):
    try:
        return None if v in (None, "") else float(v)
    except (TypeError, ValueError):
        return None


# key: (label, group, type, kinds, getter)
FIELDS: dict[str, tuple] = {
    # Plex
    "title": ("Title", "Plex", "text", "movie show", lambda c: c["item"]["title"]),
    "year": ("Year", "Plex", "number", "movie show", lambda c: c["item"].get("year")),
    "release_date": ("Release date", "Plex", "date", "movie show", lambda c: _date(c["meta"].get("originally_available"))),
    "plex_added": ("Added to Plex", "Plex", "date", "movie show", lambda c: _date(c["item"].get("added_at"))),
    "critic_rating": ("Critic rating (Plex, 0–10)", "Plex", "number", "movie show", lambda c: _num(c["meta"].get("rating"))),
    "audience_rating": ("Audience rating (Plex, 0–10)", "Plex", "number", "movie show", lambda c: _num(c["meta"].get("audience_rating"))),
    "content_rating": ("Content rating", "Plex", "text", "movie show", lambda c: c["meta"].get("content_rating")),
    "genres": ("Genres", "Plex", "list", "movie show", lambda c: c["meta"].get("genres") or []),
    "countries": ("Countries", "Plex", "list", "movie show", lambda c: c["meta"].get("countries") or []),
    "directors": ("Directors", "Plex", "list", "movie", lambda c: c["meta"].get("directors") or []),
    "studio": ("Studio", "Plex", "text", "movie show", lambda c: c["meta"].get("studio")),
    "duration": ("Length (minutes)", "Plex", "number", "movie", lambda c: (c["meta"].get("duration_ms") or 0) / 60000 or None),
    "view_count": ("Times watched (Plex owner)", "Plex", "number", "movie show",
                   lambda c: c["meta"].get("view_count") if c["item"]["kind"] == "movie" else c["meta"].get("viewed_leaf_count") or 0),
    "plays_all": ("Times watched (everyone)", "Plex", "number", "movie show", lambda c: c["watch"].get("plays", 0)),
    "viewers": ("People who watched it", "Plex", "number", "movie show", lambda c: c["watch"].get("viewers", 0)),
    "last_watched_any": ("Last watched (anyone)", "Plex", "date", "movie show", lambda c: c["watch"].get("last")),
    "user_rating": ("Your rating (Plex stars, 0–5)", "Plex", "number", "movie show",
                    lambda c: c["meta"]["user_rating"] / 2 if c["meta"].get("user_rating") is not None else None),
    "last_viewed": ("Last watched (Plex owner)", "Plex", "date", "movie show", lambda c: _date(c["meta"].get("last_viewed_at"))),
    "watched": ("Watched (Plex owner)", "Plex", "bool", "movie show",
                lambda c: bool(c["meta"].get("view_count")) if c["item"]["kind"] == "movie"
                else bool(c["meta"].get("leaf_count")) and c["meta"].get("viewed_leaf_count") == c["meta"].get("leaf_count")),
    # Radarr
    "imdb_rating": ("IMDb rating", "Radarr", "number", "movie", lambda c: _num(_r(c, "imdb"))),
    "imdb_votes": ("IMDb votes", "Radarr", "number", "movie", lambda c: _num(_r(c, "imdb", "votes"))),
    "tmdb_rating": ("TMDB rating", "Radarr", "number", "movie", lambda c: _num(_r(c, "tmdb"))),
    "tmdb_votes": ("TMDB votes", "Radarr", "number", "movie", lambda c: _num(_r(c, "tmdb", "votes"))),
    "rt_rating": ("Rotten Tomatoes (0–100)", "Radarr", "number", "movie", lambda c: _num(_r(c, "rottenTomatoes"))),
    "metacritic": ("Metacritic (0–100)", "Radarr", "number", "movie", lambda c: _num(_r(c, "metacritic"))),
    "trakt_rating": ("Trakt rating", "Radarr", "number", "movie", lambda c: _num(_r(c, "trakt"))),
    "trakt_votes": ("Trakt votes", "Radarr", "number", "movie", lambda c: _num(_r(c, "trakt", "votes"))),
    "popularity": ("TMDB popularity", "Radarr", "number", "movie", lambda c: _num(c["arr"].get("popularity"))),
    "in_cinemas": ("In cinemas", "Radarr", "date", "movie", lambda c: _date(c["arr"].get("in_cinemas"))),
    "physical_release": ("Physical release", "Radarr", "date", "movie", lambda c: _date(c["arr"].get("physical_release"))),
    "digital_release": ("Digital release", "Radarr", "date", "movie", lambda c: _date(c["arr"].get("digital_release"))),
    "certification": ("Certification", "Radarr", "text", "movie", lambda c: c["arr"].get("certification")),
    "original_language": ("Original language", "Radarr/Sonarr", "text", "movie show", lambda c: c["arr"].get("original_language")),
    "arr_added": ("Added to Radarr/Sonarr", "Radarr/Sonarr", "date", "movie show", lambda c: _date(c["arr"].get("added"))),
    "tags": ("Tags", "Radarr/Sonarr", "list", "movie show", lambda c: c["arr"].get("tags") or []),
    "collection": ("Radarr collection", "Radarr", "text", "movie", lambda c: c["arr"].get("collection")),
    "keywords": ("Keywords", "Radarr", "list", "movie", lambda c: c["arr"].get("keywords") or []),
    "monitored": ("Monitored", "Radarr/Sonarr", "bool", "movie show", lambda c: None if c["item"].get("arr_monitored") is None else bool(c["item"]["arr_monitored"])),
    "in_arr": ("In Radarr/Sonarr", "Radarr/Sonarr", "bool", "movie show", lambda c: bool(c["item"].get("arr_id"))),
    # Sonarr
    "sonarr_rating": ("Rating (Sonarr)", "Sonarr", "number", "show", lambda c: _num(_r(c, "sonarr"))),
    "sonarr_votes": ("Votes (Sonarr)", "Sonarr", "number", "show", lambda c: _num(_r(c, "sonarr", "votes"))),
    "first_aired": ("First aired", "Sonarr", "date", "show", lambda c: _date(c["arr"].get("first_aired"))),
    "last_aired": ("Last aired", "Sonarr", "date", "show", lambda c: _date(c["arr"].get("last_aired"))),
    "series_status": ("Series status (continuing, ended …)", "Sonarr", "text", "show", lambda c: c["arr"].get("status")),
    "network": ("Network", "Sonarr", "text", "show", lambda c: c["arr"].get("network")),
    "seasons": ("Seasons", "Sonarr", "number", "show", lambda c: _num(c["arr"].get("seasons"))),
    # Curatarr
    "size_gb": ("Size on disk (GB)", "Files", "number", "movie show", lambda c: round(c["size"] / 1e9, 2) if c["size"] else None),
    "gb_per_hour": ("GB per hour of runtime", "Files", "number", "movie show", lambda c: _per_hour(c)),
    "resolution": ("Resolution (2160p, 1080p …)", "Files", "text", "movie show", lambda c: c["files"].get("resolution")),
    "video_codec": ("Video codec", "Files", "text", "movie show", lambda c: c["files"].get("video_codec")),
    "dynamic_range": ("Dynamic range (SDR, HDR10, DV …)", "Files", "text", "movie show", lambda c: c["files"].get("dynamic_range")),
    "audio_languages": ("Audio languages", "Files", "list", "movie show", lambda c: c["files"].get("audio") or []),
    "subtitle_languages": ("Subtitle languages", "Files", "list", "movie show", lambda c: c["files"].get("subs") or []),
    "cf_score": ("Custom format score", "Files", "number", "movie", lambda c: _num(c["item"].get("arr_cf_score"))),
    "final": ("Locked as final", "Curatarr", "bool", "movie show", lambda c: c["final"]),
    "favourite": ("A favourite (stars, tag or final)", "Curatarr", "bool", "movie show", lambda c: bool(c.get("favourite"))),
}

OPS = {
    "number": [("lt", "is less than"), ("gt", "is more than"), ("eq", "is"), ("ne", "is not"), ("set", "has a value"), ("unset", "has no value")],
    "date": [("before", "is before"), ("after", "is after"), ("older", "is more than … days ago"), ("within", "is within the last … days"),
             ("set", "has a value"), ("unset", "has no value")],
    "text": [("eq", "is"), ("ne", "is not"), ("contains", "contains"), ("not_contains", "doesn't contain"), ("set", "has a value"), ("unset", "has no value")],
    "list": [("any", "contains any of"), ("none", "contains none of"), ("count_lt", "has fewer than … entries"), ("count_gt", "has more than … entries"),
             ("unset", "is empty")],
    "bool": [("true", "is yes"), ("false", "is no")],
}


def _show_value(v) -> str:
    if v is None or v == []:
        return "—"
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, float):
        return f"{v:g}"
    if isinstance(v, list):
        return ", ".join(map(str, v[:6])) + (" …" if len(v) > 6 else "")
    return str(v)


def check(rule: dict, ctx: dict) -> tuple[bool, str]:
    """One condition against one title: (result, "label: value")."""
    field = FIELDS.get(rule.get("field"))
    if not field:
        return False, f"unknown field {rule.get('field')}"
    label, _, typ, _, get = field
    try:
        v = get(ctx)
    except Exception:  # noqa: BLE001 - odd data: treat as no value
        v = None
    op, want = rule.get("op"), rule.get("value")
    shown = f"{label}: {_show_value(v)}"
    empty = v is None or v == "" or v == []
    if op == "set":
        return not empty, shown
    if op == "unset":
        return empty, shown
    if typ == "bool":
        return (v is True) if op == "true" else (v is False), shown
    if empty:
        return False, shown
    if typ == "number":
        w = _num(want)
        if w is None:
            return False, shown
        return {"lt": v < w, "gt": v > w, "eq": v == w, "ne": v != w}.get(op, False), shown
    if typ == "date":
        if op in ("older", "within"):
            days = _num(want)
            if days is None:
                return False, shown
            limit = _now() - timedelta(days=days)
            return (v < limit) if op == "older" else (v >= limit), shown
        w = _date(want)
        if w is None:
            return False, shown
        return (v < w) if op == "before" else (v > w) if op == "after" else False, shown
    if typ == "text":
        a, b = str(v).lower(), str(want or "").lower()
        return {"eq": a == b, "ne": a != b, "contains": b in a, "not_contains": b not in a}.get(op, False), shown
    if typ == "list":
        have = {str(x).lower() for x in v}
        wanted = {x.strip().lower() for x in re.split(r"[,;]", str(want or "")) if x.strip()}
        if op == "any":
            return bool(have & wanted), shown
        if op == "none":
            return not (have & wanted), shown
        n = _num(want) or 0
        return (len(v) < n) if op == "count_lt" else (len(v) > n) if op == "count_gt" else False, shown
    return False, shown


def _fold(results: list[tuple[bool, str]]) -> bool:
    """[(value, join-before)] with AND binding before OR."""
    groups, cur = [], []
    for value, join in results:
        if cur and join == "or":
            groups.append(cur)
            cur = []
        cur.append(value)
    if cur:
        groups.append(cur)
    return any(all(g) for g in groups) if groups else False


def evaluate(sections: list[dict], ctx: dict) -> tuple[bool, list[str]]:
    """(matches, reasons): the conditions that held, as "label: value"."""
    section_results, reasons = [], []
    for si, sec in enumerate(sections):
        rows, held = [], []
        for ri, rule in enumerate(sec.get("rules") or []):
            ok, why = check(rule, ctx)
            rows.append((ok, "and" if ri == 0 else (rule.get("join") or "and")))
            if ok:
                held.append(why)
        if not rows:
            continue
        res = _fold(rows)
        section_results.append((res, "and" if si == 0 else (sec.get("join") or "and")))
        if res:
            reasons += held
    match = _fold(section_results) if section_results else False
    return match, list(dict.fromkeys(reasons)) if match else []


# ---------------------------------------------------------------- titles

def _per_hour(c) -> float | None:
    """Storage against what it holds: size divided by running time (a series: all its episodes)."""
    ms = (c.get("runtime_s") or 0) * 1000          # the files' own length; Plex's as a fallback
    if not ms:
        ms = c["meta"].get("duration_ms") or 0
        if c["item"]["kind"] == "show":
            ms *= c["meta"].get("leaf_count") or 0
    return round(c["size"] / 1e9 / (ms / 3_600_000), 2) if c["size"] and ms else None


async def contexts(kind: str) -> list[dict]:
    """Everything the fields read, for every movie or every series. Titles already removed (still in
    Curatarr until the next sync with Plex) are left out."""
    gone = {r["item_id"] for r in await db.fetchall(
        "SELECT item_id FROM cleanup_history WHERE ok=1 AND action IN ('delete','unmonitor_delete_files')")}
    items = [i for i in await db.fetchall("SELECT * FROM item WHERE kind=?", (kind,)) if i["id"] not in gone]
    finals = {r["item_id"] for r in await db.fetchall("SELECT item_id FROM final_lock")}
    if kind == "movie":
        files = await db.fetchall("SELECT item_id, size, duration, resolution, video_codec, dynamic_range, audio_langs, sub_all_langs FROM media_file")
        owner = {}
        for f in files:
            owner.setdefault(f["item_id"], []).append(f)
    else:
        files = await db.fetchall("SELECT e.parent_id AS item_id, mf.size, mf.duration, mf.resolution, mf.video_codec, mf.dynamic_range, "
                                  "mf.audio_langs, mf.sub_all_langs, e.id AS ep FROM media_file mf JOIN item e ON e.id=mf.item_id "
                                  "WHERE e.kind='episode'")
        owner = {}
        for f in files:
            owner.setdefault(f["item_id"], []).append(f)
        finals_by_show = {}
        for r in await db.fetchall("SELECT e.parent_id, count(*) AS n, sum(fl.item_id IS NOT NULL) AS f FROM item e "
                                   "LEFT JOIN final_lock fl ON fl.item_id=e.id WHERE e.kind='episode' GROUP BY e.parent_id"):
            finals_by_show[r["parent_id"]] = r["n"] and r["n"] == r["f"]
    from . import watch
    watched = await watch.summary()
    fav = {**FAVOURITE_DEFAULTS, **(await db.get_setting("cleanup_favourites") or {})}
    out = []
    for it in items:
        fs = owner.get(it["id"], [])

        def langs(col):
            return sorted({x for f in fs for x in (f.get(col) or "").split(",") if x})
        first = fs[0] if fs else {}
        out.append({
            "item": it, "meta": json.loads(it.get("meta") or "{}"), "arr": json.loads(it.get("arr_meta") or "{}"),
            "watch": watched.get(str(it.get("plex_key")), {}),
            "size": sum(f["size"] or 0 for f in fs),
            "runtime_s": sum(float(f["duration"] or 0) for f in fs),
            "files": {"resolution": first.get("resolution"), "video_codec": first.get("video_codec"),
                      "dynamic_range": first.get("dynamic_range"), "audio": langs("audio_langs"), "subs": langs("sub_all_langs")},
            "final": (it["id"] in finals) if kind == "movie" else bool(finals_by_show.get(it["id"])),
        })
    for c in out:
        c["favourite"] = favourite(c, fav)
    return out


FAVOURITE_DEFAULTS = {"stars": 4.0, "tags": ["keep"]}


def favourite(c: dict, fav: dict) -> str | None:
    """Why a title is one of your favourites, or None. Favourites are never queued by any rule."""
    if c["final"]:
        return "locked as final"
    ur = c["meta"].get("user_rating")
    if ur is not None and fav.get("stars") and ur / 2 >= float(fav["stars"]):
        return f"you gave it {ur / 2:g} stars"
    tags = {t.lower() for t in c["arr"].get("tags") or []}
    hit = [t for t in fav.get("tags") or [] if t.lower() in tags]
    if hit:
        return f"tagged “{hit[0]}”"
    return None


def _brief(ctx: dict) -> dict:
    it = ctx["item"]
    imdb = ((ctx["arr"].get("ratings") or {}).get("imdb") or {})
    return {"id": it["id"], "title": it["title"], "year": it.get("year"), "kind": it["kind"], "size": ctx["size"],
            "in_arr": bool(it.get("arr_id")), "resolution": ctx["files"].get("resolution"),
            "imdb": imdb.get("value"), "votes": imdb.get("votes"), "rating": ctx["meta"].get("audience_rating") or ctx["meta"].get("rating")}


async def _kept(rule_id: int | None) -> set[int]:
    rows = await db.fetchall("SELECT item_id FROM cleanup_keep WHERE rule_id IS NULL OR rule_id=?", (rule_id or 0,))
    return {r["item_id"] for r in rows}


async def preview(rule: dict, limit: int = 1000) -> dict:
    """What a (draft) rule group matches now, with the reasons; nothing is stored. Titles you keep
    (saved, or picked in this draft) and titles locked as final are included, marked, so they can
    be seen and un-kept; they don't count."""
    ctxs = await contexts(rule.get("kind") or "movie")
    kept = (await _kept(rule.get("id")) | {int(i) for i in rule.get("keep_ids") or []}) - {int(i) for i in rule.get("unkeep_ids") or []}
    matched = []
    for c in ctxs:
        ok, why = evaluate(rule.get("sections") or [], c)
        if not ok:
            continue
        final = bool(rule.get("protect_final", 1) and c["favourite"])
        matched.append({**_brief(c), "reasons": why, "kept": c["item"]["id"] in kept, "final": final,
                        "protected_why": c["favourite"] if final else None})
    live = [m for m in matched if not m["kept"] and not m["final"]]
    matched.sort(key=lambda m: (m["kept"] or m["final"], m["title"].lower()))
    return {"count": len(live), "size": sum(m["size"] or 0 for m in live), "protected": len(matched) - len(live),
            "kept": sum(1 for m in matched if m["kept"]), "not_in_arr": sum(1 for m in live if not m["in_arr"]),
            "of": len(ctxs), "items": matched[:limit]}


# ---------------------------------------------------------------- rule groups

def _rule_out(r: dict) -> dict:
    return {**r, "sections": json.loads(r["sections"] or "[]"), "last_result": json.loads(r["last_result"]) if r.get("last_result") else None}


async def rules() -> list[dict]:
    out = []
    for r in await db.fetchall("SELECT * FROM cleanup_rule ORDER BY id"):
        q = await db.fetchone("SELECT count(*) AS n, coalesce(sum(size),0) AS size, min(matched_at) AS first FROM cleanup_queue WHERE rule_id=?", (r["id"],))
        due = None
        if q["first"] and r["action"] != "nothing":
            due = _iso(_date(q["first"]) + timedelta(days=r["days"]))
        out.append({**_rule_out(r), "queued": q["n"], "queued_size": q["size"], "next_due": due})
    return out


async def save(body: dict) -> dict:
    now = _iso(_now())
    fields = {"name": (body.get("name") or "Untitled").strip(), "kind": "show" if body.get("kind") == "show" else "movie",
              "enabled": int(bool(body.get("enabled", True))), "sections": json.dumps(body.get("sections") or []),
              "action": body.get("action") if body.get("action") in ACTIONS else "nothing",
              "list_exclusion": int(bool(body.get("list_exclusion", True))), "days": max(0, int(body.get("days") or 0)),
              "max_per_run": max(1, int(body.get("max_per_run") or 25)), "protect_final": int(bool(body.get("protect_final", True))),
              "plex_collection": int(bool(body.get("plex_collection"))), "collection_title": (body.get("collection_title") or "").strip() or None,
              "collection_home": int(bool(body.get("collection_home", True)))}
    if body.get("id"):
        sets = ", ".join(f"{k}=?" for k in fields)
        await db.execute(f"UPDATE cleanup_rule SET {sets}, updated_at=? WHERE id=?", (*fields.values(), now, int(body["id"])))
        rid = int(body["id"])
    else:
        cols = ", ".join(fields)
        await db.execute(f"INSERT INTO cleanup_rule ({cols}, created_at, updated_at) VALUES ({', '.join('?' * len(fields))}, ?, ?)",
                         (*fields.values(), now, now))
        rid = (await db.fetchone("SELECT max(id) AS id FROM cleanup_rule"))["id"]
    for i in body.get("keep_ids") or []:
        await keep(int(i), rid, True)
    for i in body.get("unkeep_ids") or []:
        await keep(int(i), rid, False)
        await keep(int(i), None, False)
    events.library_changed()
    return _rule_out(await db.fetchone("SELECT * FROM cleanup_rule WHERE id=?", (rid,)))


async def delete_rule(rule_id: int):
    r = await db.fetchone("SELECT * FROM cleanup_rule WHERE id=?", (rule_id,))
    if r and r.get("plex_collection_id"):
        try:
            await _plex_delete_collection(r["plex_collection_id"])
        except Exception:  # noqa: BLE001
            pass
    await db.execute("DELETE FROM cleanup_queue WHERE rule_id=?", (rule_id,))
    await db.execute("DELETE FROM cleanup_rule WHERE id=?", (rule_id,))


async def queue(rule_id: int) -> dict:
    r = await db.fetchone("SELECT * FROM cleanup_rule WHERE id=?", (rule_id,))
    if not r:
        raise LookupError("No such rule")
    rows = await db.fetchall("SELECT q.*, i.title, i.year, i.kind, i.arr_id, i.arr_meta, i.meta FROM cleanup_queue q JOIN item i ON i.id=q.item_id "
                             "WHERE q.rule_id=? ORDER BY i.sort_title", (rule_id,))

    def extra(row):
        imdb = ((json.loads(row.get("arr_meta") or "{}").get("ratings") or {}).get("imdb") or {})
        meta = json.loads(row.get("meta") or "{}")
        return {"imdb": imdb.get("value"), "votes": imdb.get("votes"), "rating": meta.get("audience_rating") or meta.get("rating")}
    out = []
    for q in rows:
        due = _date(q["matched_at"]) + timedelta(days=r["days"])
        out.append({"id": q["item_id"], "title": q["title"], "year": q["year"], "kind": q["kind"], "size": q["size"],
                    "in_arr": bool(q["arr_id"]), "matched_at": q["matched_at"], "due": _iso(due),
                    "reasons": json.loads(q["reasons"] or "[]"), "kept": False, **extra(q)})
    kept = await db.fetchall("SELECT k.*, i.year, i.kind, i.arr_id, i.arr_meta, i.meta, "
                             "(SELECT coalesce(sum(mf.size),0) FROM media_file mf JOIN item x ON x.id=mf.item_id "
                             " WHERE x.id=k.item_id OR x.parent_id=k.item_id) AS size "
                             "FROM cleanup_keep k LEFT JOIN item i ON i.id=k.item_id "
                             "WHERE k.rule_id IS NULL OR k.rule_id=? ORDER BY k.at DESC", (rule_id,))
    for k in kept:
        out.append({"id": k["item_id"], "title": k["title"], "year": k["year"], "kind": k["kind"], "size": k["size"],
                    "in_arr": bool(k["arr_id"]), "reasons": [], "kept": True, "kept_everywhere": k["rule_id"] is None,
                    **extra(k)})
        for f in ("arr_meta", "meta"):
            k.pop(f, None)
    hist = await db.fetchall("SELECT * FROM cleanup_history WHERE rule_id=? ORDER BY id DESC LIMIT 300", (rule_id,))
    return {"rule": _rule_out(r), "items": out, "kept": kept, "history": hist}


async def keep(item_id: int, rule_id: int | None, keep_it: bool = True, note: str | None = None):
    if keep_it:
        it = await db.fetchone("SELECT title FROM item WHERE id=?", (item_id,))
        await db.execute("INSERT OR IGNORE INTO cleanup_keep (item_id, rule_id, title, note, at) VALUES (?,?,?,?,?)",
                         (item_id, rule_id, (it or {}).get("title"), note, _iso(_now())))
        await db.execute("DELETE FROM cleanup_queue WHERE item_id=?" + (" AND rule_id=?" if rule_id else ""),
                         (item_id, rule_id) if rule_id else (item_id,))
    else:
        await db.execute("DELETE FROM cleanup_keep WHERE item_id=? AND coalesce(rule_id,0)=?", (item_id, rule_id or 0))
    events.library_changed()


# ---------------------------------------------------------------- Plex collection

async def _plex():
    conn = await library.plex_connection()
    if not conn:
        raise ServiceError("No Plex server configured")
    return client_for(conn)


async def _plex_delete_collection(cid: str):
    plex = await _plex()
    await plex.request("DELETE", f"/library/collections/{cid}")


async def _sync_collection(rule: dict, job: jobs.Job | None):
    """Keep the "leaving soon" collection in Plex equal to the queue (Plex's own collection API)."""
    plex = await _plex()
    title = rule.get("collection_title") or rule["name"]
    rows = await db.fetchall("SELECT i.plex_key, i.plex_section FROM cleanup_queue q JOIN item i ON i.id=q.item_id "
                             "WHERE q.rule_id=? AND i.plex_key IS NOT NULL", (rule["id"],))
    want = {r["plex_key"] for r in rows}
    section = rows[0]["plex_section"] if rows else (await db.fetchone(
        "SELECT plex_section FROM item WHERE kind=? AND plex_section IS NOT NULL LIMIT 1", (rule["kind"],)) or {}).get("plex_section")
    if not section:
        return
    cid = rule.get("plex_collection_id")
    if cid:
        try:
            await plex.get(f"/library/collections/{cid}")
        except ServiceError:
            cid = None
    if not want and not cid:
        return
    machine = ((await plex.get("/identity")) or {}).get("MediaContainer", {}).get("machineIdentifier")
    if not cid:
        res = await plex.request("POST", "/library/collections", params={"type": 1 if rule["kind"] == "movie" else 2,
                                 "title": title, "sectionId": section}, log=True, job_id=job.id if job else None,
                                 describe=f"Plex: create collection “{title}”")
        cid = str(((res or {}).get("MediaContainer", {}).get("Metadata") or [{}])[0].get("ratingKey") or "")
        if not cid:
            return
        await db.execute("UPDATE cleanup_rule SET plex_collection_id=? WHERE id=?", (cid, rule["id"]))
        if rule.get("collection_home"):
            try:
                await plex.request("POST", f"/hubs/sections/{section}/manage", params={
                    "metadataItemId": cid, "promotedToRecommended": 1, "promotedToOwnHome": 1, "promotedToSharedHome": 0})
            except ServiceError:
                pass
    children = (await plex.get(f"/library/collections/{cid}/children") or {}).get("MediaContainer", {}).get("Metadata") or []
    have = {str(c.get("ratingKey")) for c in children}
    add, drop = want - have, have - want
    if add:
        uri = f"server://{machine}/com.plexapp.plugins.library/library/metadata/{','.join(sorted(add))}"
        await plex.request("PUT", f"/library/collections/{cid}/items", params={"uri": uri}, log=True,
                           job_id=job.id if job else None, describe=f"Plex: add {len(add)} to “{title}”")
    for k in drop:
        await plex.request("DELETE", f"/library/collections/{cid}/items/{k}")


# ---------------------------------------------------------------- actions in Radarr / Sonarr

async def _arr_client(item: dict):
    kind = "radarr" if item["kind"] == "movie" else "sonarr"
    conns = await library.connections(kind)
    conn = next((c for c in conns if c["id"] == item.get("arr_conn_id")), conns[0] if conns else None)
    if not conn or not item.get("arr_id"):
        raise LookupError(f"Not in {'Radarr' if kind == 'radarr' else 'Sonarr'}; nothing is deleted without it")
    return client_for(conn), kind


async def act(item_id: int, action: str, list_exclusion: bool, job: jobs.Job | None = None) -> str:
    """Carry out one action on one title through Radarr or Sonarr."""
    item = await db.fetchone("SELECT * FROM item WHERE id=?", (item_id,))
    if not item:
        raise LookupError("Title not found")
    client, kind = await _arr_client(item)
    aid, log = item["arr_id"], {"log": True, "item_id": item_id, "job_id": job.id if job else None}
    excl = "true" if list_exclusion else "false"
    if kind == "radarr":
        if action == "delete":
            await client.request("DELETE", f"/api/v3/movie/{aid}?deleteFiles=true&addImportExclusion={excl}",
                                 describe="Radarr: delete movie and files" + (", exclude from lists" if list_exclusion else ""), **log)
            return "Deleted in Radarr with its files" + (" and excluded from lists" if list_exclusion else "")
        if action == "unmonitor_delete_files":
            m = await client.get(f"/api/v3/movie/{aid}")
            fid = ((m or {}).get("movieFile") or {}).get("id")
            if fid:
                await client.request("DELETE", "/api/v3/moviefile/bulk", json={"movieFileIds": [fid]}, describe="Radarr: delete the file", **log)
        await client.request("PUT", "/api/v3/movie/editor", json={"movieIds": [aid], "monitored": False}, describe="Radarr: unmonitor", **log)
        if list_exclusion:
            try:
                await client.request("POST", "/api/v3/exclusions", json={"tmdbId": int(item["tmdb_id"] or 0), "movieTitle": item["title"],
                                     "movieYear": item.get("year") or 0}, describe="Radarr: exclude from lists", **log)
            except ServiceError as e:
                if "already" not in str(e).lower():
                    raise
        return ("Unmonitored and deleted the file" if action == "unmonitor_delete_files" else "Unmonitored") + \
            (", excluded from lists" if list_exclusion else "")
    # Sonarr
    if action == "delete":
        await client.request("DELETE", f"/api/v3/series/{aid}?deleteFiles=true&addImportListExclusion={excl}",
                             describe="Sonarr: delete series and files" + (", exclude from lists" if list_exclusion else ""), **log)
        return "Deleted in Sonarr with its files" + (" and excluded from lists" if list_exclusion else "")
    if action == "unmonitor_delete_files":
        files = await client.get("/api/v3/episodefile", params={"seriesId": aid}) or []
        ids = [f["id"] for f in files if f.get("id")]
        if ids:
            await client.request("DELETE", "/api/v3/episodefile/bulk", json={"episodeFileIds": ids}, describe=f"Sonarr: delete {len(ids)} episode files", **log)
    await client.request("PUT", "/api/v3/series/editor", json={"seriesIds": [aid], "monitored": False}, describe="Sonarr: unmonitor", **log)
    if list_exclusion:
        try:
            await client.request("POST", "/api/v3/importlistexclusion", json={"tvdbId": int(item["tvdb_id"] or 0), "title": item["title"]},
                                 describe="Sonarr: exclude from lists", **log)
        except ServiceError as e:
            if "already" not in str(e).lower():
                raise
    return ("Unmonitored and deleted the files" if action == "unmonitor_delete_files" else "Unmonitored") + \
        (", excluded from lists" if list_exclusion else "")


async def _after(item_id: int, action: str, job: jobs.Job | None):
    """Let Plex notice: scan the folder of a removed title (Plex's partial scan)."""
    if action == "delete":
        await db.execute("UPDATE item SET arr_id=NULL, arr_monitored=NULL, arr_meta=NULL WHERE id=?", (item_id,))
    elif action in ("unmonitor", "unmonitor_delete_files"):
        await db.execute("UPDATE item SET arr_monitored=0 WHERE id=?", (item_id,))
    if action == "unmonitor":
        return
    try:
        plex = await _plex()
        item = await db.fetchone("SELECT * FROM item WHERE id=?", (item_id,))
        f = await db.fetchone("SELECT mf.plex_path FROM media_file mf JOIN item i ON i.id=mf.item_id "
                              "WHERE i.id=? OR i.parent_id=? LIMIT 1", (item_id, item_id))
        if item and f and item.get("plex_section"):
            folder = f["plex_path"].rsplit("/", 1)[0]
            if item["kind"] == "show":
                folder = folder.rsplit("/", 1)[0] if re.search(r"/(Season|Specials)[^/]*$", folder, re.I) else folder
            await plex.request("GET", f"/library/sections/{item['plex_section']}/refresh", params={"path": folder},
                               log=True, item_id=item_id, job_id=job.id if job else None, describe="Plex: scan the folder")
    except Exception:  # noqa: BLE001 - Plex notices on its next scan anyway
        pass


async def _record(rule: dict | None, item_id: int, action: str, excl: bool, ok: bool, detail: str, by: str, size: int | None):
    it = await db.fetchone("SELECT title, year, kind FROM item WHERE id=?", (item_id,)) or {}
    await db.execute("INSERT INTO cleanup_history (at, rule_id, rule_name, item_id, title, year, kind, action, list_exclusion, size, ok, detail, by) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (_iso(_now()), (rule or {}).get("id"), (rule or {}).get("name"), item_id, it.get("title"), it.get("year"), it.get("kind"),
                      action, int(excl), size, int(ok), detail, by))


async def remove_now(rule_id: int, item_ids: list[int], job: jobs.Job, action: str | None = None,
                     list_exclusion: bool | None = None) -> str:
    """Carry out an action on these titles right away (you asked for it): the one you chose, or the group's."""
    r = await db.fetchone("SELECT * FROM cleanup_rule WHERE id=?", (rule_id,))
    if not r:
        raise LookupError("No such rule")
    action = action if action in ACTIONS and action != "nothing" else r["action"]
    if action == "nothing":
        raise LookupError("Choose what to do with them")
    if list_exclusion is not None:
        r = {**r, "list_exclusion": int(bool(list_exclusion))}
    await job.set_total(len(item_ids))
    done = 0
    for iid in item_ids:
        await job.checkpoint()
        q = await db.fetchone("SELECT size FROM cleanup_queue WHERE rule_id=? AND item_id=?", (rule_id, iid))
        try:
            msg = await act(iid, action, bool(r["list_exclusion"]), job)
            await _record(r, iid, action, bool(r["list_exclusion"]), True, msg, "you", (q or {}).get("size"))
            await db.execute("DELETE FROM cleanup_queue WHERE item_id=?", (iid,))
            await _after(iid, action, job)
            done += 1
            await job.log("cleanup", f"“{(await db.fetchone('SELECT title FROM item WHERE id=?', (iid,)) or {}).get('title')}”: {msg}",
                          level="success", item_id=iid)
        except (LookupError, ServiceError) as e:
            await _record(r, iid, action, bool(r["list_exclusion"]), False, str(e), "you", (q or {}).get("size"))
            await job.log("cleanup", f"Couldn't handle item {iid}: {e}", level="error", item_id=iid)
        await job.advance()
    events.library_changed()
    return f"{done} of {len(item_ids)} handled"


async def run(job: jobs.Job, rule_id: int | None = None) -> str:
    """Every enabled rule group (or one): update its queue, its Plex collection, and act on what is due."""
    groups = await db.fetchall("SELECT * FROM cleanup_rule WHERE enabled=1" + (" AND id=?" if rule_id else "") + " ORDER BY id",
                               (rule_id,) if rule_id else ())
    await job.set_total(len(groups))
    summary = []
    for g in groups:
        await job.checkpoint()
        g = {**g, "sections": json.loads(g["sections"] or "[]")}
        ctxs = await contexts(g["kind"])
        kept = await _kept(g["id"])
        now = _now()
        matched = {}
        for c in ctxs:
            ok, why = evaluate(g["sections"], c)
            if ok and c["item"]["id"] not in kept and not (g["protect_final"] and c["favourite"]):
                matched[c["item"]["id"]] = (why, c["size"])
        old = {r["item_id"]: r for r in await db.fetchall("SELECT * FROM cleanup_queue WHERE rule_id=?", (g["id"],))}
        stmts = [("DELETE FROM cleanup_queue WHERE rule_id=? AND item_id=?", (g["id"], i)) for i in old if i not in matched]
        for i, (why, size) in matched.items():
            if i in old:
                stmts.append(("UPDATE cleanup_queue SET reasons=?, size=? WHERE rule_id=? AND item_id=?", (json.dumps(why), size, g["id"], i)))
            else:
                stmts.append(("INSERT INTO cleanup_queue (rule_id, item_id, matched_at, reasons, size) VALUES (?,?,?,?,?)",
                              (g["id"], i, _iso(now), json.dumps(why), size)))
        if stmts:
            await db.executemany(stmts)
        added, gone = len([i for i in matched if i not in old]), len([i for i in old if i not in matched])
        handled = failed = 0
        freed = 0
        if g["action"] != "nothing":
            due = await db.fetchall("SELECT * FROM cleanup_queue WHERE rule_id=? AND matched_at <= ? ORDER BY matched_at LIMIT ?",
                                    (g["id"], _iso(now - timedelta(days=g["days"])), g["max_per_run"]))
            for q in due:
                await job.checkpoint()
                try:
                    msg = await act(q["item_id"], g["action"], bool(g["list_exclusion"]), job)
                    await _record(g, q["item_id"], g["action"], bool(g["list_exclusion"]), True, msg, "rule", q["size"])
                    await db.execute("DELETE FROM cleanup_queue WHERE item_id=?", (q["item_id"],))
                    await _after(q["item_id"], g["action"], job)
                    handled += 1
                    if g["action"] != "unmonitor":
                        freed += q["size"] or 0
                    await job.log("cleanup", f"{g['name']}: “{(await db.fetchone('SELECT title FROM item WHERE id=?', (q['item_id'],)) or {}).get('title')}” – {msg}",
                                  level="success", item_id=q["item_id"])
                except (LookupError, ServiceError) as e:
                    failed += 1
                    await _record(g, q["item_id"], g["action"], bool(g["list_exclusion"]), False, str(e), "rule", q["size"])
                    await job.log("cleanup", f"{g['name']}: couldn't handle item {q['item_id']}: {e}", level="error", item_id=q["item_id"])
        if g["plex_collection"]:
            try:
                await _sync_collection(g, job)
            except (ServiceError, LookupError) as e:
                await job.log("cleanup", f"{g['name']}: Plex collection not updated: {e}", level="warning")
        result = {"at": _iso(now), "matched": len(matched), "added": added, "left": gone, "handled": handled, "failed": failed, "freed": freed}
        await db.execute("UPDATE cleanup_rule SET last_run=?, last_result=? WHERE id=?", (_iso(now), json.dumps(result), g["id"]))
        summary.append(f"{g['name']}: {len(matched)} matched" + (f", {handled} handled" if handled else "") + (f", {failed} failed" if failed else ""))
        await job.advance(message=g["name"])
    events.library_changed()
    return "; ".join(summary) or "No clean-up rules"


async def overview() -> dict:
    since = _iso(_now() - timedelta(days=30))
    h = await db.fetchone("SELECT count(*) AS n, coalesce(sum(CASE WHEN action!='unmonitor' THEN size END),0) AS freed "
                          "FROM cleanup_history WHERE ok=1 AND at >= ?", (since,))
    q = await db.fetchone("SELECT count(DISTINCT item_id) AS n, coalesce(sum(size),0) AS size FROM cleanup_queue")
    return {"rules": await rules(), "queued": q["n"], "queued_size": q["size"], "handled_30d": h["n"], "freed_30d": h["freed"],
            "fields": [{"key": k, "label": v[0], "group": v[1], "type": v[2], "kinds": v[3].split()} for k, v in FIELDS.items()],
            "ops": {t: [{"key": k, "label": lbl} for k, lbl in ops] for t, ops in OPS.items()}, "actions": ACTIONS,
            "favourites": {**FAVOURITE_DEFAULTS, **(await db.get_setting("cleanup_favourites") or {})},
            "has": {"radarr": bool(await library.connections("radarr")), "sonarr": bool(await library.connections("sonarr"))}}


async def history(limit: int = 300) -> list[dict]:
    return await db.fetchall("SELECT * FROM cleanup_history ORDER BY id DESC LIMIT ?", (limit,))
