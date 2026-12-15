"""Edit metadata in Plex, with field locks, and fix matches.

Plex stays the place metadata lives. Curatarr reads the item live from Plex, shows what
Radarr/Sonarr know as suggestions, writes changes back with the field locked (so Plex's
next refresh doesn't undo them) and logs every change.
"""
import asyncio

from . import db, events, library
from .clients import ServiceError, client_for

# name in Plex, label, kind of value, which item kinds have it
FIELDS = [
    ("title", "Title", "text", ("movie", "show", "episode")),
    ("titleSort", "Sort title", "text", ("movie", "show")),
    ("originalTitle", "Original title", "text", ("movie", "show")),
    ("year", "Year", "number", ("movie", "show")),
    ("originallyAvailableAt", "Release date", "date", ("movie", "show", "episode")),
    ("summary", "Summary", "longtext", ("movie", "show", "episode")),
    ("tagline", "Tagline", "text", ("movie",)),
    ("studio", "Studio / network", "text", ("movie", "show")),
    ("contentRating", "Content rating", "text", ("movie", "show")),
    ("genre", "Genres", "tags", ("movie", "show")),
]
FIELD_NAMES = {f[0] for f in FIELDS}


def _plex_values(row: dict) -> dict:
    out = {name: row.get(name) for name, _, kind, _ in FIELDS if kind != "tags"}
    out["genre"] = [g["tag"] for g in row.get("Genre", []) or []]
    return out


def _arr_suggestions(kind: str, a: dict | None) -> dict:
    if not a:
        return {}
    date = (a.get("inCinemas") or a.get("digitalRelease") or a.get("firstAired") or "")[:10] or None
    s = {
        "title": a.get("title"),
        "originalTitle": a.get("originalTitle"),
        "year": a.get("year") or None,
        "originallyAvailableAt": date,
        "summary": a.get("overview"),
        "studio": a.get("studio") or a.get("network"),
        "contentRating": a.get("certification"),
        "genre": a.get("genres") or None,
    }
    return {k: v for k, v in s.items() if v not in (None, "", [])}


async def _item(item_id):
    item = await db.fetchone("SELECT * FROM item WHERE id=?", (item_id,))
    if not item:
        raise LookupError("Item not found")
    conn = await library.plex_connection()
    if not conn:
        raise ServiceError("No Plex server configured")
    return item, client_for(conn)


async def _arr_record(item):
    if not item["arr_id"] or item["kind"] == "episode":
        return None, None
    kind = "radarr" if item["kind"] == "movie" else "sonarr"
    for conn in await library.connections(kind):
        client = client_for(conn)
        try:
            data = await (client.movie(item["arr_id"]) if kind == "radarr" else client.one_series(item["arr_id"]))
            return data, conn
        except ServiceError:
            continue
    return None, None


async def read(item_id: int) -> dict:
    item, plex = await _item(item_id)
    row = await plex.metadata(item["plex_key"])
    if not row:
        raise LookupError("Plex no longer has this item")
    locked = {f["name"] for f in row.get("Field", []) or [] if f.get("locked")}
    arr, arr_conn = await _arr_record(item)
    values = _plex_values(row)
    suggestions = _arr_suggestions(item["kind"], arr)
    fields = []
    for name, label, kind, kinds in FIELDS:
        if item["kind"] not in kinds:
            continue
        sug = suggestions.get(name)
        cur = values.get(name)
        differs = sug is not None and (sorted(sug) != sorted(cur or []) if kind == "tags" else str(sug) != str(cur or ""))
        fields.append({"name": name, "label": label, "kind": kind, "value": cur, "locked": name in locked,
                       "suggestion": sug if differs else None})
    missing = [f["label"] for f in fields if f["name"] in ("summary", "year", "genre", "originallyAvailableAt")
               and not f["value"]]
    return {"fields": fields, "missing": missing, "source": arr_conn["name"] if arr_conn else None,
            "guid": row.get("guid"), "has_poster": bool(row.get("thumb"))}


async def write(item_id: int, changes: dict, locks: dict) -> dict:
    """changes: {field: new value}; locks: {field: bool}. Changed fields are locked unless told otherwise."""
    item, plex = await _item(item_id)
    unknown = (set(changes) | set(locks)) - FIELD_NAMES
    if unknown:
        raise ValueError(f"Unknown fields: {', '.join(sorted(unknown))}")
    row = await plex.metadata(item["plex_key"])
    current = _plex_values(row or {})
    scalar = {k: v for k, v in changes.items() if k != "genre"}
    tags = {"genre": [t.strip() for t in changes["genre"] if t.strip()]} if "genre" in changes else None
    all_locks = {**{k: True for k in changes}, **locks}
    if not (scalar or tags or all_locks):
        return await read(item_id)
    labels = dict((f[0], f[1]) for f in FIELDS)
    described = ", ".join(labels[k] for k in changes) or "locks"
    await plex.edit(item["plex_key"], scalar, locks=all_locks, tags=tags, current_tags={"genre": current["genre"]},
                    item_id=item_id, describe=f"Plex: set {described} on “{item['title']}”")
    for k, v in changes.items():
        before = current.get(k)
        await events.log("plex", f"{labels[k]}: {_short(before)} → {_short(v)}", item_id=item_id,
                         detail={"field": k, "before": before, "after": v})
    await library.refresh_plex_item(item["plex_key"])
    return await read(item_id)


def _short(v):
    if isinstance(v, list):
        v = ", ".join(v)
    v = "" if v is None else str(v)
    return f"“{v[:60]}…”" if len(v) > 60 else f"“{v}”" if v else "(empty)"


async def search_matches(item_id: int, title=None, year=None) -> list[dict]:
    item, plex = await _item(item_id)
    queries = []
    if title or year:
        queries.append((title, year))
    else:
        arr, _ = await _arr_record(item)
        if arr:
            if item["kind"] == "movie" and arr.get("tmdbId"):
                queries.append((f"tmdb-{arr['tmdbId']}", None))
            if item["kind"] == "show" and arr.get("tvdbId"):
                queries.append((f"tvdb-{arr['tvdbId']}", None))
            if arr.get("imdbId"):
                queries.append((f"imdb-{arr['imdbId']}", None))
            queries.append((arr.get("title"), arr.get("year")))
        queries.append((item["title"], item["year"]))
    seen, results = set(), []
    for t, y in queries:
        try:
            found = await plex.matches(item["plex_key"], title=t, year=y)
        except ServiceError:
            continue
        for r in found:
            if r.get("guid") in seen:
                continue
            seen.add(r.get("guid"))
            results.append({"guid": r.get("guid"), "name": r.get("name"), "year": r.get("year"),
                            "score": r.get("score"), "summary": r.get("summary"), "thumb": r.get("thumb"),
                            "query": t})
    await events.log("plex", f"Searched Plex for matches for “{item['title']}”: {len(results)} found", item_id=item_id)
    return results


def _id_queries(kind: str, ids: dict) -> list[str]:
    order = ("tmdb", "imdb") if kind == "movie" else ("tvdb", "tmdb", "imdb")
    return [f"{k}-{ids[k]}" for k in order if ids.get(k)]


async def match_to_arr(item_id: int, ids: dict, follow: bool = True) -> dict:
    """Match the Plex item to the title Radarr/Sonarr has: search Plex by the Arr's id ("tmdb-…",
    "imdb-…", "tvdb-…") and take what Plex finds for that id. The id is the identity, so the year
    doesn't have to agree (Plex and Radarr often differ by a year); afterwards Curatarr checks that
    Plex really carries the id. ids: tmdb, imdb, tvdb, title, year."""
    item, plex = await _item(item_id)
    pick, query, seen = None, None, []
    for q in _id_queries(item["kind"], ids):
        try:
            found = await plex.matches(item["plex_key"], title=q)
        except ServiceError:
            continue
        seen.append(f"{q}: {len(found)}")
        # A search by id gives one sure hit. A list of suggestions means Plex fell back to a title search.
        sure = [r for r in found if (r.get("score") or 0) >= 100] or (found if len(found) == 1 else [])
        if sure:
            pick, query = sure[0], q
            break
    if not pick:
        raise LookupError(f"Plex found nothing for {ids.get('title') or item['title']} by id "
                          f"({', '.join(seen) or ', '.join(_id_queries(item['kind'], ids)) or 'no ids'}); use Search to pick by hand")
    before = {"guid": item.get("plex_guid"), "title": item["title"], "year": item["year"]}
    await plex.fix_match(item["plex_key"], pick["guid"], pick.get("name"), pick.get("year"), item_id=item_id,
                         describe=f"Plex: match “{item['title']}” to “{pick.get('name')}” ({pick.get('year') or '?'}) by {query}")
    if follow:
        asyncio.create_task(_verify_match(item_id, item["plex_key"], ids, relink=True, before=before))
    return {"ok": True, "name": pick.get("name"), "year": pick.get("year"), "by": query, "before": before}


async def _verify_match(item_id: int, plex_key: str, ids: dict, relink: bool, before: dict | None = None) -> bool:
    """After Plex has refreshed: does the item now carry the Arr's id?"""
    for delay in (5, 20):
        await asyncio.sleep(delay)
        await library.refresh_plex_item(plex_key)
    after = await db.fetchone("SELECT title, year, tmdb_id, imdb_id, tvdb_id, kind FROM item WHERE id=?", (item_id,))
    key = "tmdb" if after and after["kind"] == "movie" else "tvdb"
    ok = bool(after and ids.get(key) and str(after[f"{key}_id"]) == str(ids[key]))
    if after:
        await events.log("plex", (f"Matched to {ids.get('title') or after['title']}: “{after['title']}” ({after['year']}), "
                                  f"{key.upper()} {after[f'{key}_id']}") if ok else
                         (f"Plex matched “{after['title']}” but it carries {key.upper()} {after[f'{key}_id'] or '–'}, "
                          f"not {ids.get(key)}; check it with Search"),
                         level="success" if ok else "warning", item_id=item_id)
    if not ok:
        await undo_match(item_id, plex_key, before)
    if relink:
        from . import jobs
        await jobs.start("link", "Link Radarr/Sonarr", library.link_job)
    return ok


async def undo_match(item_id: int, plex_key: str, before: dict | None) -> None:
    """Put the previous match back when Plex didn't end up with the Arr's id."""
    if not before or not before.get("guid") or not str(before["guid"]).startswith("plex://"):
        return
    _, plex = await _item(item_id)
    try:
        await plex.fix_match(plex_key, before["guid"], before.get("title"), before.get("year"), item_id=item_id,
                             describe=f"Plex: put the previous match “{before.get('title')}” back")
        await events.log("plex", f"Put the previous match “{before.get('title')}” back, since the new one didn't carry the right id",
                         level="warning", item_id=item_id)
        for delay in (5, 15):
            await asyncio.sleep(delay)
            await library.refresh_plex_item(plex_key)
    except ServiceError as e:
        await events.log("plex", f"Couldn't put the previous match back: {e}", level="error", item_id=item_id)


async def apply_match(item_id: int, guid: str, name: str, year=None) -> dict:
    item, plex = await _item(item_id)
    await plex.fix_match(item["plex_key"], guid, name, year, item_id=item_id,
                         describe=f"Plex: match “{item['title']}” to “{name}” ({year or '?'})")
    await events.log("plex", "Plex is downloading the new metadata; this page updates when it's done", item_id=item_id)

    async def follow_up():
        # Plex refreshes in the background after a match. Pick up the result, then relink Arr by the new ids.
        from . import jobs
        for delay in (5, 20):
            await asyncio.sleep(delay)
            await library.refresh_plex_item(item["plex_key"])
        after = await db.fetchone("SELECT title, year, tmdb_id, imdb_id, tvdb_id FROM item WHERE id=?", (item_id,))
        if after:
            await events.log("plex", f"Matched: “{after['title']}” ({after['year']}) – TMDB {after['tmdb_id'] or '–'}, "
                             f"IMDb {after['imdb_id'] or '–'}" + (f", TVDB {after['tvdb_id']}" if after['tvdb_id'] else ""),
                             level="success", item_id=item_id)
        await jobs.start("link", "Link Radarr/Sonarr", library.link_job)

    asyncio.create_task(follow_up())
    return {"ok": True}


GAP_FIELDS = ("summary", "year", "originallyAvailableAt", "genre", "studio", "contentRating")
FILL_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta_filled (
    item_id    INTEGER PRIMARY KEY,   -- a movie or a series
    checked_at TEXT NOT NULL,
    filled     TEXT
);
"""


async def fill_gaps(item_id: int, every_days: int = 30) -> dict:
    """Empty fields in Plex filled from Radarr/Sonarr – never a field that has a value or is locked.
    Checked at most every `every_days` per title. Returns {"filled": [...], "no_poster": bool}."""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    seen = await db.fetchone("SELECT checked_at FROM meta_filled WHERE item_id=?", (item_id,))
    if seen and seen["checked_at"] >= (now - timedelta(days=every_days)).isoformat(timespec="seconds"):
        return {"filled": [], "no_poster": False, "skipped": True}
    info = await read(item_id)
    changes = {}
    for f in info["fields"]:
        if f["name"] in GAP_FIELDS and not f["locked"] and not f["value"] and f.get("suggestion"):
            changes[f["name"]] = f["suggestion"]
    if changes:
        # Filled fields are locked, so Plex's agent doesn't blank them again.
        await write(item_id, changes, {})
    await db.execute("INSERT INTO meta_filled (item_id, checked_at, filled) VALUES (?,?,?) ON CONFLICT(item_id) DO UPDATE "
                     "SET checked_at=excluded.checked_at, filled=excluded.filled",
                     (item_id, now.isoformat(timespec="seconds"), ",".join(changes) or None))
    labels = dict((f[0], f[1]) for f in FIELDS)
    return {"filled": [labels[k] for k in changes], "no_poster": not info.get("has_poster")}
