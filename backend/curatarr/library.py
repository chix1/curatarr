"""Import the library from Plex and link it to Radarr and Sonarr by TMDB/TVDB id."""
import asyncio
import json
import re
from pathlib import Path

from . import db, events, jobs
from .clients import ServiceError, client_for

_sync_counter = 0


async def connections(kind: str, enabled_only=True):
    sql = "SELECT * FROM connection WHERE kind=?" + (" AND enabled=1" if enabled_only else "")
    return await db.fetchall(sql + " ORDER BY id", (kind,))


async def plex_connection():
    rows = await connections("plex")
    return rows[0] if rows else None


def _guids(row: dict) -> dict:
    ids = {}
    for g in row.get("Guid", []) or []:
        m = re.match(r"(imdb|tmdb|tvdb)://(.+)", g.get("id", ""))
        if m:
            ids[m.group(1)] = m.group(2)
    # Legacy agents keep the id inside the main guid.
    legacy = row.get("guid", "")
    m = re.match(r"com\.plexapp\.agents\.(imdb|themoviedb|thetvdb)://([^?/]+)", legacy)
    if m:
        ids.setdefault({"imdb": "imdb", "themoviedb": "tmdb", "thetvdb": "tvdb"}[m.group(1)], m.group(2))
    return ids


def _matched(row: dict) -> int:
    guid = row.get("guid", "") or ""
    return 0 if (not guid or guid.startswith("local://") or "agents.none://" in guid) else 1


def _rating_source(image):
    """'rottentomatoes://image.rating.ripe' → 'Rotten Tomatoes', 'imdb://image.rating' → 'IMDb' …"""
    if not image:
        return None
    src = image.split("://")[0]
    return {"rottentomatoes": "Rotten Tomatoes", "imdb": "IMDb", "themoviedb": "TMDB", "tmdb": "TMDB"}.get(src, src)


def _meta(row: dict) -> dict:
    keep = {
        "originally_available": row.get("originallyAvailableAt"),
        "content_rating": row.get("contentRating"),
        "studio": row.get("studio"),
        "tagline": row.get("tagline"),
        "rating": row.get("rating"),
        "audience_rating": row.get("audienceRating"),
        "rating_source": _rating_source(row.get("ratingImage")),
        "audience_rating_source": _rating_source(row.get("audienceRatingImage")),
        "rating_image": row.get("ratingImage"),
        "audience_rating_image": row.get("audienceRatingImage"),
        "duration_ms": row.get("duration"),
        "genres": [g["tag"] for g in row.get("Genre", []) or []],
        "directors": [g["tag"] for g in row.get("Director", []) or []],
        "countries": [g["tag"] for g in row.get("Country", []) or []],
        "edition": row.get("editionTitle"),
        "child_count": row.get("childCount"),
        "leaf_count": row.get("leafCount"),
        "view_count": row.get("viewCount"),            # the Plex owner's views
        "user_rating": row.get("userRating"),          # the owner's own stars, 0–10
        "last_viewed_at": row.get("lastViewedAt"),
        "viewed_leaf_count": row.get("viewedLeafCount"),
    }
    return {k: v for k, v in keep.items() if v not in (None, [], "")}


async def upsert_item(row: dict, kind: str, section: str, parent_id=None, sync_id=0) -> int:
    ids = _guids(row)
    values = dict(
        kind=kind, parent_id=parent_id, title=row.get("title") or "?", sort_title=row.get("titleSort") or row.get("title"),
        year=row.get("year"), season=row.get("parentIndex") if kind == "episode" else None,
        episode=row.get("index") if kind == "episode" else None, summary=row.get("summary"),
        plex_key=str(row["ratingKey"]), plex_section=str(section), plex_thumb=row.get("thumb"),
        plex_art=row.get("art"), plex_guid=row.get("guid"), plex_matched=_matched(row),
        tmdb_id=ids.get("tmdb"), imdb_id=ids.get("imdb"), tvdb_id=ids.get("tvdb"),
        meta=json.dumps(_meta(row)), added_at=row.get("addedAt"), seen_sync=sync_id,
    )
    cols = ", ".join(values)
    marks = ", ".join("?" * len(values))
    updates = ", ".join(f"{k}=excluded.{k}" for k in values if k != "plex_key")
    await db.execute_nocommit(f"INSERT INTO item({cols}) VALUES ({marks}) ON CONFLICT(plex_key) DO UPDATE SET {updates}, "
                     "updated_at=datetime('now')", tuple(values.values()))
    item = await db.fetchone("SELECT id FROM item WHERE plex_key=?", (values["plex_key"],))
    item_id = item["id"]
    if kind in ("movie", "episode"):
        paths = []
        for media in row.get("Media", []) or []:
            for part in media.get("Part", []) or []:
                if part.get("file"):
                    paths.append((part["file"], part.get("size")))
        for path, size in paths:
            await db.execute_nocommit(
                "INSERT INTO media_file(item_id, plex_path, plex_size) VALUES (?,?,?) "
                "ON CONFLICT(item_id, plex_path) DO UPDATE SET plex_size=excluded.plex_size",
                (item_id, path, size))
        if paths:
            marks = ",".join("?" * len(paths))
            await db.execute_nocommit(f"DELETE FROM media_file WHERE item_id=? AND plex_path NOT IN ({marks})",
                             (item_id, *[p for p, _ in paths]))
    return item_id


async def sync_plex(job: jobs.Job, sync_id: int) -> dict:
    conn = await plex_connection()
    if not conn:
        raise ServiceError("No Plex server configured. Add one under Settings → Connections.")
    plex = client_for(conn)
    identity = await plex.get("/identity")
    await db.set_setting("plex_machine_id", (identity or {}).get("MediaContainer", {}).get("machineIdentifier"))
    excluded = set(map(str, await db.get_setting("plex_excluded_sections") or []))
    all_sections = [s for s in await plex.sections() if s.get("type") in ("movie", "show")]
    await db.set_setting("plex_sections", [
        {"key": str(s["key"]), "title": s.get("title"), "type": s.get("type"),
         "locations": [l.get("path") for l in s.get("Location", []) or []]} for s in all_sections])
    sections = [s for s in all_sections if str(s["key"]) not in excluded]
    skipped = [s for s in all_sections if str(s["key"]) in excluded]
    await job.log("plex", f"Reading {len(sections)} libraries from {conn['name']}: "
                  + ", ".join(s["title"] for s in sections)
                  + (f" (left out: {', '.join(s['title'] for s in skipped)})" if skipped else ""))
    await index_other_sections(plex, skipped)
    counts = {"movie": 0, "show": 0, "episode": 0}
    for s in sections:
        key = s["key"]
        if s["type"] == "movie":
            await job.message(f"Plex: {s['title']}")
            async for row in plex.section_items(key):
                await upsert_item(row, "movie", key, sync_id=sync_id)
                counts["movie"] += 1
                if counts["movie"] % 200 == 0:
                    await db.commit()
                    await job.message(f"Plex: {s['title']} – {counts['movie']} movies")
        else:
            await job.message(f"Plex: {s['title']} (series)")
            show_ids = {}
            async for row in plex.section_items(key, type_=2):
                show_ids[str(row["ratingKey"])] = await upsert_item(row, "show", key, sync_id=sync_id)
                counts["show"] += 1
            await db.commit()
            await job.message(f"Plex: {s['title']} (episodes)")
            async for row in plex.section_items(key, type_=4):
                parent = show_ids.get(str(row.get("grandparentRatingKey")))
                if parent is None:
                    continue
                await upsert_item(row, "episode", key, parent_id=parent, sync_id=sync_id)
                counts["episode"] += 1
                if counts["episode"] % 500 == 0:
                    await db.commit()
                    await job.message(f"Plex: {s['title']} – {counts['episode']} episodes")
    await db.commit()
    removed = await db.fetchone("SELECT count(*) AS n FROM item WHERE seen_sync<>?", (sync_id,))
    if removed["n"]:
        await db.execute("DELETE FROM item WHERE seen_sync<>?", (sync_id,))
    await job.log("plex", f"Plex: {counts['movie']} movies, {counts['show']} series, {counts['episode']} episodes"
                  + (f", {removed['n']} removed since last sync" if removed["n"] else ""), level="success")
    return counts


async def index_other_sections(plex, sections):
    """Remember only the ids of excluded libraries, so Unmatched doesn't report them as missing."""
    await db.execute("DELETE FROM plex_other")
    for s in sections:
        type_ = None if s["type"] == "movie" else 2
        async for row in plex.section_items(s["key"], type_=type_):
            ids = _guids(row)
            await db.execute_nocommit(
                "INSERT OR REPLACE INTO plex_other(plex_key, section, kind, title, year, tmdb_id, imdb_id, tvdb_id) "
                "VALUES (?,?,?,?,?,?,?,?)", (str(row["ratingKey"]), str(s["key"]), s["type"], row.get("title"),
                                             row.get("year"), ids.get("tmdb"), ids.get("imdb"), ids.get("tvdb")))
    await db.commit()


async def _profiles(client):
    try:
        return {p["id"]: p for p in await client.quality_profiles() or []}
    except ServiceError:
        return {}


def _cf(file: dict | None, profile: dict | None):
    """Custom formats of a file with the score each one gets in the profile."""
    if not file:
        return None
    scores = {f.get("format"): f.get("score", 0) for f in (profile or {}).get("formatItems", []) or []}
    formats = [{"name": c.get("name"), "score": scores.get(c.get("id"), 0)} for c in file.get("customFormats") or []]
    formats.sort(key=lambda f: -abs(f["score"]))
    return {"score": file.get("customFormatScore"), "formats": formats,
            "release_group": file.get("releaseGroup"), "quality": ((file.get("quality") or {}).get("quality") or {}).get("name")}


async def _tag_names(client) -> dict:
    try:
        return {t["id"]: t.get("label") for t in await client.get("/api/v3/tag") or []}
    except Exception:  # noqa: BLE001 - tags are a nicety
        return {}


def _ratings(r: dict | None) -> dict:
    """Radarr: {imdb: {value, votes}, tmdb: ..., rottenTomatoes, metacritic, trakt}; Sonarr: {value, votes}."""
    if not r:
        return {}
    if "value" in r:
        return {"sonarr": {"value": r.get("value"), "votes": r.get("votes")}}
    return {k: {"value": v.get("value"), "votes": v.get("votes")} for k, v in r.items() if isinstance(v, dict)}


def _movie_meta(m: dict, tags: dict) -> dict:
    """What the clean-up rules can filter on, as Radarr has it."""
    return {k: v for k, v in {
        "ratings": _ratings(m.get("ratings")), "popularity": m.get("popularity"), "genres": m.get("genres") or [],
        "tags": [tags.get(t, str(t)) for t in m.get("tags") or []], "added": m.get("added"),
        "in_cinemas": m.get("inCinemas"), "physical_release": m.get("physicalRelease"), "digital_release": m.get("digitalRelease"),
        "runtime": m.get("runtime"), "certification": m.get("certification"), "studio": m.get("studio"),
        "original_language": (m.get("originalLanguage") or {}).get("name"), "status": m.get("status"),
        "size_on_disk": m.get("sizeOnDisk"), "has_file": m.get("hasFile"), "collection": (m.get("collection") or {}).get("title"),
        "year": m.get("year"), "keywords": m.get("keywords") or [],
    }.items() if v not in (None, "", [], {})}


def _series_meta(s: dict, tags: dict) -> dict:
    st = s.get("statistics") or {}
    return {k: v for k, v in {
        "ratings": _ratings(s.get("ratings")), "genres": s.get("genres") or [], "tags": [tags.get(t, str(t)) for t in s.get("tags") or []],
        "added": s.get("added"), "first_aired": s.get("firstAired"), "last_aired": s.get("lastAired"), "status": s.get("status"),
        "network": s.get("network"), "runtime": s.get("runtime"), "certification": s.get("certification"),
        "original_language": (s.get("originalLanguage") or {}).get("name"), "year": s.get("year"),
        "size_on_disk": st.get("sizeOnDisk"), "episode_files": st.get("episodeFileCount"), "episodes": st.get("totalEpisodeCount"),
        "seasons": st.get("seasonCount"), "ended": s.get("ended"),
    }.items() if v not in (None, "", [], {})}


async def sync_arr(job: jobs.Job):
    """Link Plex items to Radarr movies and Sonarr series. Plex stays the source of the library."""
    for conn in await connections("radarr"):
        radarr = client_for(conn)
        movies = await radarr.movies()
        profiles = await _profiles(radarr)
        tags = await _tag_names(radarr)
        by_tmdb = {str(m.get("tmdbId")): m for m in movies if m.get("tmdbId")}
        rows = await db.fetchall("SELECT id, tmdb_id FROM item WHERE kind='movie'")
        statements, linked = [], 0
        for r in rows:
            m = by_tmdb.get(str(r["tmdb_id"])) if r["tmdb_id"] else None
            if not m:
                continue
            linked += 1
            mf = m.get("movieFile") or {}
            quality = ((mf.get("quality") or {}).get("quality") or {}).get("name")
            profile = profiles.get(m.get("qualityProfileId"))
            cf = _cf(mf, profile) if mf else None
            statements.append(("UPDATE item SET arr_id=?, arr_monitored=?, arr_path=?, arr_quality=?, arr_conn_id=?, "
                               "arr_cf_score=?, arr_cf_min=?, arr_cf=?, arr_profile_id=?, arr_cf_cutoff=?, arr_meta=? WHERE id=?",
                               (m["id"], int(bool(m.get("monitored"))), mf.get("path") or m.get("path"), quality, conn["id"],
                                (cf or {}).get("score"), (cf or {}).get("score"), json.dumps(cf) if cf else None,
                                m.get("qualityProfileId"), (profile or {}).get("cutoffFormatScore"),
                                json.dumps(_movie_meta(m, tags)), r["id"])))
        catalog = [("DELETE FROM arr_item WHERE conn_id=?", (conn["id"],))]
        for m in movies:
            mf = m.get("movieFile") or {}
            catalog.append(("INSERT INTO arr_item(conn_id, kind, arr_id, title, year, tmdb_id, imdb_id, title_slug, path, "
                            "file_path, file_count, size, monitored) VALUES (?, 'movie', ?,?,?,?,?,?,?,?,?,?,?)",
                            (conn["id"], m["id"], m.get("title"), m.get("year"), _s(m.get("tmdbId")), m.get("imdbId"),
                             m.get("titleSlug"), m.get("path"), mf.get("path"), 1 if m.get("hasFile") else 0,
                             mf.get("size") or m.get("sizeOnDisk"), int(bool(m.get("monitored"))))))
        catalog += await _unmapped_folders(radarr, conn)
        await db.executemany([("UPDATE item SET arr_id=NULL, arr_monitored=NULL, arr_path=NULL, arr_quality=NULL, "
                               "arr_conn_id=NULL, arr_cf_score=NULL, arr_cf_min=NULL, arr_cf=NULL, arr_profile_id=NULL, "
                               "arr_cf_cutoff=NULL, arr_meta=NULL WHERE kind='movie'", ())] + statements + catalog)
        await job.log("radarr", f"{conn['name']}: {len(movies)} movies in Radarr, {linked} linked to Plex by TMDB id",
                      level="success")
    for conn in await connections("sonarr"):
        sonarr = client_for(conn)
        series = await sonarr.series()
        profiles = await _profiles(sonarr)
        tags = await _tag_names(sonarr)
        by_tvdb = {str(s.get("tvdbId")): s for s in series if s.get("tvdbId")}
        rows = await db.fetchall("SELECT id, tvdb_id FROM item WHERE kind='show'")
        statements, linked = [], 0
        for r in rows:
            s = by_tvdb.get(str(r["tvdb_id"])) if r["tvdb_id"] else None
            if not s:
                continue
            linked += 1
            profile = profiles.get(s.get("qualityProfileId"))
            statements.append(("UPDATE item SET arr_id=?, arr_monitored=?, arr_path=?, arr_conn_id=?, arr_profile_id=?, "
                               "arr_cf_cutoff=?, arr_meta=? WHERE id=?",
                               (s["id"], int(bool(s.get("monitored"))), s.get("path"), conn["id"], s.get("qualityProfileId"),
                                (profile or {}).get("cutoffFormatScore"), json.dumps(_series_meta(s, tags)), r["id"])))
        catalog = [("DELETE FROM arr_item WHERE conn_id=?", (conn["id"],))]
        for s_ in series:
            st = s_.get("statistics") or {}
            catalog.append(("INSERT INTO arr_item(conn_id, kind, arr_id, title, year, tmdb_id, imdb_id, tvdb_id, title_slug, "
                            "path, file_count, size, monitored) VALUES (?, 'series', ?,?,?,?,?,?,?,?,?,?,?)",
                            (conn["id"], s_["id"], s_.get("title"), s_.get("year"), _s(s_.get("tmdbId")), s_.get("imdbId"),
                             _s(s_.get("tvdbId")), s_.get("titleSlug"), s_.get("path"), st.get("episodeFileCount") or 0,
                             st.get("sizeOnDisk"), int(bool(s_.get("monitored"))))))
        catalog += await _unmapped_folders(sonarr, conn)
        await db.executemany([("UPDATE item SET arr_id=NULL, arr_monitored=NULL, arr_path=NULL, arr_conn_id=NULL, "
                               "arr_profile_id=NULL, arr_cf_cutoff=NULL, arr_meta=NULL WHERE kind='show'", ())]
                             + statements + catalog)
        await _sonarr_scores(job, sonarr, conn, by_tvdb, profiles)
        await job.log("sonarr", f"{conn['name']}: {len(series)} series in Sonarr, {linked} linked to Plex by TVDB id",
                      level="success")


async def _sonarr_scores(job, sonarr, conn, by_tvdb, profiles):
    """Custom format score per episode file (one request per series, four at a time)."""
    shows = await db.fetchall("SELECT id, tvdb_id FROM item WHERE kind='show' AND arr_conn_id=?", (conn["id"],))
    sem = asyncio.Semaphore(4)
    await job.message(f"Sonarr: custom format scores for {len(shows)} series")

    async def one(show):
        s = by_tvdb.get(str(show["tvdb_id"]))
        async with sem:
            try:
                files = await sonarr.episode_files(s["id"])
            except ServiceError:
                return
        profile = profiles.get(s.get("qualityProfileId"))
        by_name = {Path(f.get("path") or "").name: f for f in files or []}
        eps = await db.fetchall("SELECT e.id, mf.plex_path FROM item e JOIN media_file mf ON mf.item_id=e.id "
                                "WHERE e.parent_id=?", (show["id"],))
        scores = []
        for e in eps:
            f = by_name.get(Path(e["plex_path"]).name)
            cf = _cf(f, profile) if f else None
            if cf and cf["score"] is not None:
                scores.append(cf["score"])
            await db.execute_nocommit("UPDATE item SET arr_cf_score=?, arr_cf=?, arr_quality=? WHERE id=?",
                                      ((cf or {}).get("score"), json.dumps(cf) if cf else None, (cf or {}).get("quality"), e["id"]))
        await db.execute_nocommit("UPDATE item SET arr_cf_score=?, arr_cf_min=? WHERE id=?",
                                  (max(scores) if scores else None, min(scores) if scores else None, show["id"]))

    await asyncio.gather(*(one(s) for s in shows if by_tvdb.get(str(s["tvdb_id"]))))
    await db.commit()


def _s(v):
    return str(v) if v not in (None, 0, "") else None


async def _unmapped_folders(client, conn):
    """Folders in Radarr/Sonarr root folders that no movie or series points at."""
    out = []
    try:
        roots = await client.root_folders()
    except ServiceError:
        return out
    for r in roots or []:
        for f in r.get("unmappedFolders") or []:
            out.append(("INSERT INTO arr_item(conn_id, kind, title, path) VALUES (?, 'folder', ?, ?)",
                        (conn["id"], f.get("name"), f.get("path"))))
    return out


async def link_job(job: jobs.Job):
    await sync_arr(job)
    events.library_changed()
    return "Linked to Radarr/Sonarr"


async def full_sync(job: jobs.Job):
    global _sync_counter
    row = await db.fetchone("SELECT coalesce(max(seen_sync),0)+1 AS n FROM item")
    _sync_counter = row["n"]
    await job.set_total(None)
    counts = await sync_plex(job, _sync_counter)
    events.library_changed()
    try:
        await sync_arr(job)
    except ServiceError as exc:
        await job.log("curatarr", f"Linking to Radarr/Sonarr failed: {exc}", level="warning")
    events.library_changed()
    from . import watch
    try:
        await watch.sync(job)
    except ServiceError as exc:
        await job.log("plex", f"Reading Plex's watch history failed: {exc}", level="warning")
    # Follow up with the incremental technical scan.
    from . import scanner
    await job.message("Reading new and changed files")
    await scanner.scan(job, mode="pending")
    return f"{counts['movie']} movies, {counts['show']} series, {counts['episode']} episodes"


async def refresh_plex_item(rating_key: str, follow_up: bool = True):
    """Pull one item from Plex after a live notification and take Plex's track info.

    Plex reports an item as processed when it has scanned it; its detailed media analysis often
    finishes a little later. So Plex is asked once more two minutes on. The file is only read with
    ffprobe when Plex has no track info for it."""
    conn = await plex_connection()
    if not conn:
        return
    plex = client_for(conn)
    row = await plex.metadata(rating_key)
    if not row:
        return
    kind = row.get("type")
    section = str(row.get("librarySectionID", ""))
    if section in set(map(str, await db.get_setting("plex_excluded_sections") or [])):
        return
    if kind == "movie":
        item_id = await upsert_item(row, "movie", section, sync_id=await _current_sync())
    elif kind == "show":
        item_id = await upsert_item(row, "show", section, sync_id=await _current_sync())
    elif kind == "episode":
        parent = await db.fetchone("SELECT id FROM item WHERE plex_key=?", (str(row.get("grandparentRatingKey")),))
        if not parent:
            show = await plex.metadata(row.get("grandparentRatingKey"))
            if not show:
                return
            parent_id = await upsert_item(show, "show", section, sync_id=await _current_sync())
        else:
            parent_id = parent["id"]
        item_id = await upsert_item(row, "episode", section, parent_id=parent_id, sync_id=await _current_sync())
    else:
        return
    await db.commit()
    await events.log("plex", f"Plex updated “{row.get('title')}” – refreshed", item_id=item_id)
    from . import plexmedia, scanner
    mappings = await db.get_setting("path_mappings")
    files = await db.fetchall("SELECT * FROM media_file WHERE item_id=?", (item_id,))
    filled = await plexmedia.fill(files, fresh=True) if files else set()
    for f in files:
        if f["id"] not in filled:
            await scanner.probe_file(f, mappings)
    await db.commit()
    events.item_changed(item_id, kind)
    events.library_changed()
    if follow_up and kind in ("movie", "episode"):
        async def again():
            await asyncio.sleep(120)
            try:
                await refresh_plex_item(rating_key, follow_up=False)
            except Exception as exc:  # noqa: BLE001
                await events.log("plex", f"Could not re-read “{row.get('title')}” from Plex: {exc}", level="warning")
        asyncio.create_task(again())


async def remove_plex_item(rating_key: str):
    row = await db.fetchone("SELECT id, title FROM item WHERE plex_key=?", (rating_key,))
    if row:
        await db.execute("DELETE FROM item WHERE id=?", (row["id"],))
        await events.log("plex", f"“{row['title']}” was removed from Plex")
        events.library_changed()


async def _current_sync():
    row = await db.fetchone("SELECT coalesce(max(seen_sync),0) AS n FROM item")
    return row["n"]
