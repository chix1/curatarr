"""Replace a file through Radarr/Sonarr interactive search.

Shows the current file the way Radarr/Sonarr see it (quality, custom formats with their
scores, release group, where it came from), searches the indexers through Radarr/Sonarr,
and grabs the release the user picks. Radarr/Sonarr do the download and import; Curatarr
follows the queue and refreshes the title in Plex when it's done.
"""
import asyncio
import json
import time
from datetime import datetime, timezone

from . import db, events, jobs, library
from .clients import ServiceError, client_for

_cache: dict[int, dict] = {}   # item_id -> {"at": ts, "releases": {guid: release}}


async def _context(item_id: int):
    item = await db.fetchone("SELECT * FROM item WHERE id=?", (item_id,))
    if not item:
        raise LookupError("Item not found")
    show = item
    if item["kind"] == "episode":
        show = await db.fetchone("SELECT * FROM item WHERE id=?", (item["parent_id"],))
    if not show["arr_id"] or not show["arr_conn_id"]:
        raise ServiceError(f"This title isn't linked to {'Radarr' if item['kind'] == 'movie' else 'Sonarr'}")
    conn = await db.fetchone("SELECT * FROM connection WHERE id=?", (show["arr_conn_id"],))
    if not conn:
        raise ServiceError("The Radarr/Sonarr connection for this title was removed")
    return item, show, conn, client_for(conn)


def _profile_view(p):
    if not p:
        return None
    cutoff_name = None
    for q in p.get("items", []) or []:
        qid = (q.get("quality") or {}).get("id") or q.get("id")
        if qid == p.get("cutoff"):
            cutoff_name = (q.get("quality") or {}).get("name") or q.get("name")
    return {"name": p.get("name"), "upgrade_allowed": p.get("upgradeAllowed"), "cutoff_quality": cutoff_name,
            "cutoff_score": p.get("cutoffFormatScore"), "min_score": p.get("minFormatScore"),
            "min_upgrade_score": p.get("minUpgradeFormatScore")}


def _quality_rank(p):
    """Position of each quality in the profile (higher = preferred)."""
    rank, n = {}, 0
    for q in (p or {}).get("items", []) or []:
        members = q.get("items") or [q]
        for m in members:
            name = (m.get("quality") or {}).get("name") or m.get("name")
            if name:
                rank[name] = n
        n += 1
    return rank


def _scores(p):
    return {f.get("format"): f.get("score", 0) for f in (p or {}).get("formatItems", []) or []}


def _file_view(f, profile, scores):
    if not f:
        return None
    mi = f.get("mediaInfo") or {}
    return {
        "path": f.get("path"), "size": f.get("size"), "date_added": f.get("dateAdded"),
        "quality": ((f.get("quality") or {}).get("quality") or {}).get("name"),
        "revision": (f.get("quality") or {}).get("revision"),
        "score": f.get("customFormatScore"),
        "formats": sorted([{"name": c.get("name"), "score": scores.get(c.get("id"), 0)} for c in f.get("customFormats") or []],
                          key=lambda x: -abs(x["score"])),
        "release_group": f.get("releaseGroup"), "scene_name": f.get("sceneName"), "edition": f.get("edition"),
        "languages": [l.get("name") for l in f.get("languages") or []],
        "media_info": {k: mi.get(k) for k in ("videoCodec", "videoDynamicRangeType", "videoBitDepth", "resolution",
                                              "audioCodec", "audioChannels", "audioLanguages", "subtitles", "runTime")
                       if mi.get(k) not in (None, "")},
        "quality_cutoff_not_met": f.get("qualityCutoffNotMet"),
    }


async def current(item_id: int) -> dict:
    item, show, conn, client = await _context(item_id)
    profiles = {p["id"]: p for p in await client.quality_profiles() or []}
    out = {"arr": conn["kind"], "arr_name": conn["name"], "arr_url": conn["url"], "kind": item["kind"]}
    if conn["kind"] == "radarr":
        m = await client.movie(show["arr_id"])
        profile = profiles.get(m.get("qualityProfileId"))
        out.update(title=m.get("title"), year=m.get("year"), monitored=m.get("monitored"), slug=m.get("titleSlug"),
                   profile=_profile_view(profile), file=_file_view(m.get("movieFile"), profile, _scores(profile)))
        history = await client.history_for(show["arr_id"])
    else:
        s = await client.one_series(show["arr_id"])
        profile = profiles.get(s.get("qualityProfileId"))
        out.update(title=s.get("title"), year=s.get("year"), monitored=s.get("monitored"), slug=s.get("titleSlug"),
                   profile=_profile_view(profile))
        files = {f["id"]: f for f in await client.episode_files(show["arr_id"]) or []}
        episodes = await client.episodes(show["arr_id"])
        scores = _scores(profile)
        if item["kind"] == "episode":
            ep = next((e for e in episodes if e.get("seasonNumber") == item["season"] and e.get("episodeNumber") == item["episode"]), None)
            out["episode_id"] = ep and ep["id"]
            out["season"] = item["season"]
            out["file"] = _file_view(files.get((ep or {}).get("episodeFileId")), profile, scores)
        else:
            seasons = {}
            for e in episodes:
                f = files.get(e.get("episodeFileId"))
                sn = seasons.setdefault(e.get("seasonNumber"), {"season": e.get("seasonNumber"), "episodes": 0, "files": 0,
                                                                "scores": [], "qualities": {}})
                sn["episodes"] += 1
                if f:
                    sn["files"] += 1
                    if f.get("customFormatScore") is not None:
                        sn["scores"].append(f["customFormatScore"])
                    q = ((f.get("quality") or {}).get("quality") or {}).get("name")
                    sn["qualities"][q] = sn["qualities"].get(q, 0) + 1
            out["seasons"] = [{**v, "min_score": min(v["scores"]) if v["scores"] else None,
                               "max_score": max(v["scores"]) if v["scores"] else None, "scores": None}
                              for v in sorted(seasons.values(), key=lambda x: x["season"])]
        history = await client.history_for(show["arr_id"])
    recs = history if isinstance(history, list) else (history or {}).get("records", [])
    out["history"] = [{"date": h.get("date"), "event": h.get("eventType"), "source_title": h.get("sourceTitle"),
                       "quality": ((h.get("quality") or {}).get("quality") or {}).get("name"),
                       "score": h.get("customFormatScore"),
                       "indexer": (h.get("data") or {}).get("indexer"), "client": (h.get("data") or {}).get("downloadClient")}
                      for h in sorted(recs, key=lambda h: h.get("date") or "", reverse=True)[:12]]
    out["queue"] = await _queue(client, conn, show["arr_id"])
    return out


async def _queue(client, conn, arr_id):
    try:
        q = await client.queue_for(arr_id)
    except ServiceError:
        return []
    recs = q if isinstance(q, list) else (q or {}).get("records", [])
    return [{"title": r.get("title"), "status": r.get("status"), "state": r.get("trackedDownloadState"),
             "size": r.get("size"), "left": r.get("sizeleft"), "eta": r.get("timeleft"),
             "quality": ((r.get("quality") or {}).get("quality") or {}).get("name"),
             "messages": [m for s in r.get("statusMessages") or [] for m in s.get("messages") or []],
             "download_id": r.get("downloadId")} for r in recs]


def _age(r):
    if r.get("ageMinutes") is not None and r["ageMinutes"] < 120:
        return f"{int(r['ageMinutes'])} min"
    if r.get("ageHours") is not None and r["ageHours"] < 48:
        return f"{int(r['ageHours'])} h"
    return f"{r.get('age', 0)} d"


async def search(item_id: int, season: int | None = None) -> dict:
    item, show, conn, client = await _context(item_id)
    profiles = {p["id"]: p for p in await client.quality_profiles() or []}
    cur = await current(item_id)
    if conn["kind"] == "radarr":
        m = await client.movie(show["arr_id"])
        profile = profiles.get(m.get("qualityProfileId"))
        raw = await client.releases(show["arr_id"], item_id=item_id, describe=f"Radarr: interactive search for “{show['title']}”")
    else:
        s = await client.one_series(show["arr_id"])
        profile = profiles.get(s.get("qualityProfileId"))
        if item["kind"] == "episode" and season is None:
            raw = await client.releases(episode_id=cur.get("episode_id"), item_id=item_id,
                                        describe=f"Sonarr: interactive search for {show['title']} S{item['season']:02d}E{item['episode']:02d}")
        else:
            if season is None:
                raise ValueError("Choose a season")
            raw = await client.releases(series_id=show["arr_id"], season=season, item_id=item_id,
                                        describe=f"Sonarr: interactive search for {show['title']} season {season}")
    scores, rank = _scores(profile), _quality_rank(profile)
    cur_file = cur.get("file") or {}
    cur_score = cur_file.get("score")
    cur_rank = rank.get(cur_file.get("quality"))
    releases = []
    for r in raw or []:
        q = ((r.get("quality") or {}).get("quality") or {}).get("name")
        rel = {
            "guid": r.get("guid"), "indexer_id": r.get("indexerId"), "indexer": r.get("indexer"), "title": r.get("title"),
            "protocol": r.get("protocol"), "size": r.get("size"), "age": _age(r), "age_hours": r.get("ageHours"),
            "seeders": r.get("seeders"), "leechers": r.get("leechers"), "quality": q,
            "proper": ((r.get("quality") or {}).get("revision") or {}).get("version", 1) > 1,
            "score": r.get("customFormatScore"),
            "formats": sorted([{"name": c.get("name"), "score": scores.get(c.get("id"), 0)} for c in r.get("customFormats") or []],
                              key=lambda x: -abs(x["score"])),
            "approved": r.get("approved"), "rejected": r.get("rejected"), "temporarily_rejected": r.get("temporarilyRejected"),
            "rejections": [x if isinstance(x, str) else x.get("reason") for x in r.get("rejections") or []],
            "download_allowed": r.get("downloadAllowed"), "languages": [l.get("name") for l in r.get("languages") or []],
            "release_group": r.get("releaseGroup"), "edition": r.get("edition"), "flags": r.get("indexerFlags"),
            "info_url": r.get("infoUrl"), "full_season": r.get("fullSeason"), "episodes": r.get("episodeNumbers"),
            "quality_weight": r.get("qualityWeight"),
            "score_delta": (r["customFormatScore"] - cur_score) if r.get("customFormatScore") is not None and cur_score is not None else None,
            "quality_delta": (rank[q] - cur_rank) if q in rank and cur_rank is not None else None,
            "size_delta": (r["size"] - cur_file["size"]) if r.get("size") and cur_file.get("size") else None,
        }
        releases.append(rel)
    _cache[item_id] = {"at": time.time(), "conn_id": conn["id"], "releases": {r["guid"]: r for r in releases},
                       "season": season if season is not None else item.get("season")}
    approved = sum(1 for r in releases if r["approved"])
    await events.log(conn["kind"], f"Interactive search found {len(releases)} releases ({approved} accepted by the profile)",
                     item_id=item_id)
    return {"releases": releases, "current": cur_file, "profile": _profile_view(profile),
            "searched_at": datetime.now(timezone.utc).isoformat()}


async def grab(item_id: int, guid: str) -> int:
    cached = _cache.get(item_id)
    rel = cached and cached["releases"].get(guid)
    if not rel or time.time() - cached["at"] > 1800:
        raise ValueError("Search again – the results are more than 30 minutes old")
    from . import locks
    await locks.guard(item_id, cached.get("season") if rel.get("full_season") else None)
    if not rel.get("full_season"):
        await locks.guard(item_id)
    item, show, conn, client = await _context(item_id)
    await client.grab(guid, rel["indexer_id"], item_id=item_id,
                      describe=f"{conn['kind'].capitalize()}: grab “{rel['title']}” (score {rel['score']}, {rel['quality']})")
    await events.log(conn["kind"], f"Replacing with “{rel['title']}” – {rel['quality']}, score {rel['score']}"
                     + (f" ({rel['score_delta']:+d} vs current)" if rel.get("score_delta") is not None else ""),
                     level="success", item_id=item_id, detail={"rejections": rel["rejections"]} if rel["rejections"] else None)
    return await jobs.start(f"replace:{item_id}", f"Replace “{show['title']}”",
                            lambda job: _follow(job, item_id, show, conn, rel), item_id=item_id, exclusive=False)


async def _follow(job: jobs.Job, item_id, show, conn, rel):
    """Follow the download in Radarr/Sonarr's queue until it's imported."""
    client = client_for(conn)
    seen = False
    for _ in range(24 * 180):   # up to 24 h, every 20 s
        await job.checkpoint()
        queue = await _queue(client, conn, show["arr_id"])
        mine = next((q for q in queue if q["title"] == rel["title"]), None) or (queue[0] if len(queue) == 1 else None)
        if mine:
            seen = True
            pct = 100 * (1 - (mine["left"] or 0) / mine["size"]) if mine.get("size") else 0
            await job.message(f"{mine['status']} · {pct:.0f}%" + (f" · {mine['eta']} left" if mine.get("eta") else "")
                              + (f" · {mine['messages'][0]}" if mine["messages"] else ""))
            if mine["state"] in ("importBlocked", "importFailed", "failedPending"):
                await job.log(conn["kind"], f"Import needs attention in {conn['name']}: {'; '.join(mine['messages']) or mine['state']}",
                              level="warning", item_id=item_id)
        elif seen:
            break
        await asyncio.sleep(20)
    await job.log(conn["kind"], "Download finished and left the queue; refreshing the title", level="success", item_id=item_id)
    await asyncio.sleep(30)   # let Radarr/Sonarr import and tell Plex
    await library.refresh_plex_item(show["plex_key"])
    await jobs.start("link", "Link Radarr/Sonarr", library.link_job)
    return "Replaced"
