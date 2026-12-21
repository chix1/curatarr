"""Bazarr: what it knows about a title, why it did or did not replace a subtitle, and locking.

Locking: Bazarr has no per-subtitle lock. A movie or series without a language profile is left
alone completely: no searches for missing languages and no upgrades of earlier downloads
(Bazarr's upgrade check skips titles without a profile). Curatarr removes the profile, remembers
the one that was there so it can be put back, and checks regularly that it is still removed,
since Bazarr can set profiles again from Radarr/Sonarr tags.

For series, Bazarr keeps the profile on the whole series, so a lock covers every episode.
"""
from datetime import datetime, timezone

from . import db, events, library
from .clients.base import ServiceError
from .clients.services import client_for

ACTIONS = {1: "Downloaded", 2: "Deleted", 3: "Manually downloaded", 4: "Upgraded", 5: "Uploaded",
           6: "Synced", 7: "Translated", 8: "Blacklisted", 9: "Mods applied"}


async def _client():
    conns = await library.connections("bazarr")
    if not conns:
        raise LookupError("Bazarr is not connected")
    return client_for(conns[0])


async def _target(item_id: int) -> dict:
    """Bazarr ids for a title: movie (radarr id) or episode (sonarr series + episode id) or series."""
    item = await db.fetchone("SELECT id, kind, title, arr_id, arr_episode_id, parent_id FROM item WHERE id=?", (item_id,))
    if not item:
        raise LookupError("Title not found")
    if item["kind"] == "movie":
        if not item["arr_id"]:
            raise LookupError("This movie is not linked to Radarr, so Bazarr can't be asked about it")
        return {"kind": "movie", "radarr_id": item["arr_id"], "title": item["title"], "item_id": item_id}
    if item["kind"] == "episode":
        parent = await db.fetchone("SELECT id, title, arr_id FROM item WHERE id=?", (item["parent_id"],))
        series_id = item["arr_id"] or (parent or {}).get("arr_id")
        if not series_id or not item["arr_episode_id"]:
            raise LookupError("This episode is not linked to Sonarr, so Bazarr can't be asked about it")
        return {"kind": "episode", "series_id": series_id, "episode_id": item["arr_episode_id"],
                "title": item["title"], "series_title": (parent or {}).get("title"), "item_id": item_id,
                "series_item_id": item["parent_id"]}
    if not item["arr_id"]:
        raise LookupError("This series is not linked to Sonarr")
    return {"kind": "series", "series_id": item["arr_id"], "title": item["title"], "item_id": item_id}


def _first(data):
    rows = (data or {}).get("data", data) if isinstance(data, dict) else data
    return (rows or [None])[0] if isinstance(rows, list) else rows


async def _profiles(client) -> dict:
    data = await client.get("/api/system/languages/profiles")
    rows = data if isinstance(data, list) else (data or {}).get("data", [])
    return {p["profileId"]: p for p in rows or []}


def _lang(entry) -> str:
    if isinstance(entry, dict):
        code = entry.get("code2") or entry.get("language") or entry.get("code3") or entry.get("name") or "?"
        flags = (" forced" if str(entry.get("forced")).lower() == "true" else "") + \
                (" HI" if str(entry.get("hi")).lower() == "true" else "")
        return f"{code.upper()}{flags}"
    return str(entry)


async def status(item_id: int) -> dict:
    t = await _target(item_id)
    client = await _client()
    profiles = await _profiles(client)
    if t["kind"] == "movie":
        info = _first(await client.get("/api/movies", params={"radarrid[]": t["radarr_id"]}))
        history = await client.get("/api/movies/history", params={"radarrid": t["radarr_id"], "length": 10})
        lock = await db.fetchone("SELECT * FROM bazarr_lock WHERE kind='movie' AND arr_id=?", (t["radarr_id"],))
        profile_id = (info or {}).get("profileId")
    else:
        series = _first(await client.get("/api/series", params={"seriesid[]": t["series_id"]}))
        profile_id = (series or {}).get("profileId")
        info = series if t["kind"] == "series" else _first(
            await client.get("/api/episodes", params={"episodeid[]": t["episode_id"]}))
        history = (await client.get("/api/episodes/history", params={"episodeid": t["episode_id"], "length": 10})
                   if t["kind"] == "episode" else {"data": []})
        lock = await db.fetchone("SELECT * FROM bazarr_lock WHERE kind='series' AND arr_id=?", (t["series_id"],))
    if not info:
        return {"known": False, "kind": t["kind"], "reason": "Bazarr doesn't know this title (yet). Sync Bazarr with Radarr/Sonarr."}
    profile = profiles.get(profile_id) if profile_id else None
    hist = []
    for h in ((history or {}).get("data", history) if isinstance(history, dict) else history or [])[:10]:
        hist.append({"action": ACTIONS.get(h.get("action"), str(h.get("action"))), "when": h.get("timestamp") or h.get("parsed_timestamp"),
                     "language": _lang(h.get("language")), "provider": h.get("provider"), "score": h.get("score"),
                     "description": h.get("description"), "upgradable": bool(h.get("upgradable")),
                     "matches": h.get("matches") or [], "dont_matches": h.get("dont_matches") or []})
    missing = [_lang(x) for x in (info.get("missing_subtitles") or [])]
    present = [{"language": _lang(x), "path": x.get("path"), "embedded": not x.get("path")}
               for x in (info.get("subtitles") or []) if isinstance(x, dict)]
    upgradable = [h for h in hist if h["upgradable"]]
    if lock and profile_id is None:
        state, why = "locked", "Locked by Curatarr: Bazarr will not search for or replace any subtitle here."
    elif lock:
        state, why = "lock_lost", "Was locked by Curatarr, but Bazarr has a language profile again (for example from a tag). It may replace subtitles."
    elif profile_id is None:
        state, why = "unmanaged", "No language profile in Bazarr: it does not search for or replace subtitles here."
    elif missing:
        state, why = "wanted", f"Bazarr is looking for {', '.join(missing)}: it searches automatically on its schedule."
    elif upgradable:
        state, why = "upgradable", (f"Bazarr may still replace {', '.join(sorted({h['language'] for h in upgradable}))} "
                                    "with a better-scoring download (upgrade window).")
    else:
        state, why = "complete", "Every language in the profile is present and nothing is up for upgrade, so Bazarr leaves it alone."
    return {"known": True, "kind": t["kind"], "state": state, "why": why,
            "profile": {"id": profile_id, "name": (profile or {}).get("name")} if profile_id else None,
            "profile_languages": [_lang(x) for x in (profile or {}).get("items", [])],
            "missing": missing, "present": present, "history": hist,
            "lock": {"kind": lock["kind"], "locked_at": lock["locked_at"], "previous_profile": lock["previous_profile"]} if lock else None,
            "series_title": t.get("series_title")}


async def lock(item_id: int, *, reason: str = "") -> dict:
    t = await _target(item_id)
    client = await _client()
    if t["kind"] == "movie":
        kind, arr_id, title = "movie", t["radarr_id"], t["title"]
        current = (_first(await client.get("/api/movies", params={"radarrid[]": arr_id})) or {}).get("profileId")
        await client.request("POST", "/api/movies", data={"radarrid": arr_id, "profileid": "none"}, log=True,
                             item_id=item_id, describe=f"Lock “{title}” in Bazarr (remove language profile)")
    else:
        kind, arr_id = "series", t["series_id"]
        title = t.get("series_title") or t["title"]
        current = (_first(await client.get("/api/series", params={"seriesid[]": arr_id})) or {}).get("profileId")
        await client.request("POST", "/api/series", data={"seriesid": arr_id, "profileid": "none"}, log=True,
                             item_id=item_id, describe=f"Lock series “{title}” in Bazarr (remove language profile)")
    old = await db.fetchone("SELECT previous_profile FROM bazarr_lock WHERE kind=? AND arr_id=?", (kind, arr_id))
    previous = (old or {}).get("previous_profile") if current is None else current
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    await db.execute("INSERT INTO bazarr_lock (kind, arr_id, item_id, title, previous_profile, locked_at, checked_at) "
                     "VALUES (?,?,?,?,?,?,?) ON CONFLICT(kind, arr_id) DO UPDATE SET checked_at=excluded.checked_at, "
                     "previous_profile=coalesce(bazarr_lock.previous_profile, excluded.previous_profile)",
                     (kind, arr_id, t.get("series_item_id") or item_id, title, previous, now, now))
    await events.log("bazarr", f"Locked {'series ' if kind == 'series' else ''}“{title}” in Bazarr{(' – ' + reason) if reason else ''}",
                     level="success", item_id=item_id)
    events.item_changed(item_id, None)
    return {"locked": True, "kind": kind, "previous_profile": previous}


async def unlock(item_id: int) -> dict:
    t = await _target(item_id)
    client = await _client()
    kind, arr_id = ("movie", t["radarr_id"]) if t["kind"] == "movie" else ("series", t["series_id"])
    row = await db.fetchone("SELECT * FROM bazarr_lock WHERE kind=? AND arr_id=?", (kind, arr_id))
    profile = (row or {}).get("previous_profile")
    if profile is not None:
        path, key = ("/api/movies", "radarrid") if kind == "movie" else ("/api/series", "seriesid")
        await client.request("POST", path, data={key: arr_id, "profileid": str(profile)}, log=True, item_id=item_id,
                             describe=f"Unlock “{(row or {}).get('title') or t['title']}” in Bazarr (profile {profile} back)")
    await db.execute("DELETE FROM bazarr_lock WHERE kind=? AND arr_id=?", (kind, arr_id))
    await events.log("bazarr", f"Unlocked “{(row or {}).get('title') or t['title']}” in Bazarr"
                     + ("" if profile is not None else " (it had no profile before, so none was set)"), item_id=item_id)
    events.item_changed(item_id, None)
    return {"locked": False, "profile": profile}


async def lock_after_approval(sub_id: int) -> dict | None:
    """Approving a movie's subtitle locks the movie in Bazarr, so it never replaces it.
    Episodes are not locked automatically, since that would lock the whole series."""
    row = await db.fetchone("SELECT s.item_id, i.kind FROM subtitle s JOIN item i ON i.id=s.item_id WHERE s.id=?", (sub_id,))
    if not row or row["kind"] != "movie":
        return None
    try:
        return await lock(row["item_id"], reason="a subtitle was approved")
    except (LookupError, ServiceError) as exc:
        return {"locked": False, "error": str(exc)}


async def verify_locks(job=None) -> str:
    """Put locks back that Bazarr lost (it can set profiles again from Radarr/Sonarr tags)."""
    rows = await db.fetchall("SELECT * FROM bazarr_lock")
    if not rows:
        return "No Bazarr locks"
    try:
        client = await _client()
    except LookupError:
        return "Bazarr is not connected"
    fixed = 0
    for r in rows:
        path, key, param = ("/api/movies", "radarrid", "radarrid[]") if r["kind"] == "movie" else ("/api/series", "seriesid", "seriesid[]")
        info = _first(await client.get(path, params={param: r["arr_id"]}))
        if info and info.get("profileId") is not None:
            await client.request("POST", path, data={key: r["arr_id"], "profileid": "none"}, log=True, item_id=r["item_id"],
                                 describe=f"Lock “{r['title']}” in Bazarr again")
            await events.log("bazarr", f"Bazarr had a language profile on “{r['title']}” again; locked it again",
                             level="warning", item_id=r["item_id"])
            fixed += 1
        await db.execute("UPDATE bazarr_lock SET checked_at=? WHERE id=?",
                         (datetime.now(timezone.utc).isoformat(timespec="seconds"), r["id"]))
    return f"Checked {len(rows)} Bazarr locks" + (f", {fixed} put back" if fixed else "")


async def file_scores(item_id: int) -> dict[str, dict]:
    """Bazarr's score for each subtitle file it downloaded for this movie or episode, by file name:
    the newest download, upgrade or manual pick of that file in Bazarr's history."""
    t = await _target(item_id)
    client = await _client()
    if t["kind"] == "movie":
        history = await client.get("/api/movies/history", params={"radarrid": t["radarr_id"], "length": 200})
    elif t["kind"] == "episode":
        history = await client.get("/api/episodes/history", params={"episodeid": t["episode_id"], "length": 200})
    else:
        return {}
    out: dict[str, dict] = {}
    for h in ((history or {}).get("data", history) if isinstance(history, dict) else history or []):
        path, score = h.get("subtitles_path"), h.get("score")
        if not path or not score or h.get("action") not in (1, 3, 4, 6):   # downloaded, manual, upgraded, translated
            continue
        name = path.replace("\\", "/").rsplit("/", 1)[-1]
        if name not in out:
            out[name] = {"score": score, "provider": h.get("provider"), "when": h.get("timestamp") or h.get("parsed_timestamp"),
                         "action": ACTIONS.get(h.get("action"), str(h.get("action")))}
    return out


async def _history_count(client, t) -> int:
    if t["kind"] == "movie":
        h = await client.get("/api/movies/history", params={"radarrid": t["radarr_id"], "length": 1})
    else:
        h = await client.get("/api/episodes/history", params={"episodeid": t["episode_id"], "length": 1})
    return int((h or {}).get("total", 0)) if isinstance(h, dict) else len(h or [])


async def auto_search(item_id: int, language: str, *, hi: bool = False, forced: bool = False) -> dict:
    """Let Bazarr pick and download the best subtitle for one language (replaces the current one)."""
    t = await _target(item_id)
    if t["kind"] == "series":
        raise LookupError("Pick an episode")
    client = await _client()
    from . import versions
    await versions.keep_all(item_id)
    await versions.unpin(item_id, language)          # you (or Curate, for a missing one) asked for a new one
    before = await _history_count(client, t)
    form = {"language": language, "hi": str(hi), "forced": str(forced)}
    if t["kind"] == "movie":
        await client.request("PATCH", "/api/movies/subtitles", data={"radarrid": t["radarr_id"], **form}, timeout=300,
                             log=True, item_id=item_id, describe=f"Bazarr: search {language.upper()} for “{t['title']}”")
    else:
        await client.request("PATCH", "/api/episodes/subtitles",
                             data={"seriesid": t["series_id"], "episodeid": t["episode_id"], **form}, timeout=300,
                             log=True, item_id=item_id, describe=f"Bazarr: search {language.upper()} for “{t['title']}”")
    after = await _history_count(client, t)
    replaced = after > before
    if replaced:
        await _keep_new(item_id, language)
    msg = (f"Bazarr downloaded a new {language.upper()} subtitle" if replaced else
           f"Bazarr found no {language.upper()} subtitle above its minimum score; nothing was replaced")
    await events.log("bazarr", msg, level="success" if replaced else "info", item_id=item_id)
    return {"replaced": replaced, "message": msg}


async def _keep_new(item_id: int, language: str):
    """The file Bazarr just wrote, as it came, joins the title's history with where it's from."""
    from . import scanner, versions
    got = await versions.video_of(item_id)
    if not got:
        return
    try:
        scores = await file_scores(item_id)
    except Exception:  # noqa: BLE001
        scores = {}
    for s in scanner.find_sidecars(str(got[1])):
        info = scores.get(s["file"])
        if s["language"] == language and info:
            await versions.keep_file(item_id, got[1].parent / s["file"], how=f"Downloaded by Bazarr from {info['provider']}, score {info['score']}")


async def manual_search(item_id: int) -> dict:
    t = await _target(item_id)
    if t["kind"] == "series":
        raise LookupError("Pick an episode")
    client = await _client()
    if t["kind"] == "movie":
        data = await client.get("/api/providers/movies", params={"radarrid": t["radarr_id"]}, timeout=300)
    else:
        data = await client.get("/api/providers/episodes", params={"episodeid": t["episode_id"]}, timeout=300)
    rows = (data or {}).get("data", data) if isinstance(data, dict) else data or []
    out = []
    for r in rows or []:
        out.append({"provider": r.get("provider"), "language": (r.get("language") or "").lower(), "score": r.get("score"),
                    "orig_score": r.get("orig_score"), "hi": str(r.get("hearing_impaired")).lower() == "true",
                    "forced": str(r.get("forced")).lower() == "true", "release_info": r.get("release_info") or [],
                    "matches": r.get("matches") or [], "dont_matches": r.get("dont_matches") or [],
                    "uploader": r.get("uploader"), "url": r.get("url"), "original_format": r.get("original_format"),
                    "subtitle": r.get("subtitle")})
    out.sort(key=lambda r: -(r["score"] or 0))
    return {"results": out}


async def manual_download(item_id: int, result: dict, quiet: bool = False) -> dict:
    t = await _target(item_id)
    client = await _client()
    lang = (result.get("language") or "").split("-")[0]
    from . import versions
    await versions.keep_all(item_id)
    if lang:
        await versions.unpin(item_id, lang)
    form = {"hi": str(bool(result.get("hi"))), "forced": str(bool(result.get("forced"))),
            "original_format": str(result.get("original_format") or "False"), "provider": result["provider"],
            "subtitle": result["subtitle"]}
    if t["kind"] == "movie":
        await client.request("POST", "/api/providers/movies", data={"radarrid": t["radarr_id"], **form}, timeout=300,
                             log=True, item_id=item_id, describe=f"Bazarr: download {result.get('language', '').upper()} from {result['provider']}")
    else:
        await client.request("POST", "/api/providers/episodes",
                             data={"seriesid": t["series_id"], "episodeid": t["episode_id"], **form}, timeout=300,
                             log=True, item_id=item_id, describe=f"Bazarr: download {result.get('language', '').upper()} from {result['provider']}")
    if lang and not quiet:
        await _keep_new(item_id, lang)
    return {"ok": True}
