"""HTTP API. The UI only uses these endpoints, so everything it shows is also scriptable."""
import asyncio
import hashlib
import json
import re

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse

from pathlib import Path
from . import __version__, db, events, jobs, library, scanner
from .clients import KINDS, ServiceError, client_for
from .db import CONFIG_DIR

router = APIRouter(prefix="/api")
POSTER_CACHE = CONFIG_DIR / "cache" / "images"


# ---------------------------------------------------------------- live events

@router.get("/events")
async def stream(request: Request):
    q = events.subscribe()

    async def gen():
        try:
            yield "retry: 3000\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=20)
                    yield f"event: {msg['event']}\ndata: {json.dumps(msg['data'], default=str)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            events.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/status")
async def status():
    conns = await db.fetchall("SELECT kind, name, status FROM connection WHERE enabled=1")
    running = await db.fetchall("SELECT * FROM job WHERE status IN ('running','paused') ORDER BY id")
    return {"version": __version__, "connections": conns, "running": running,
            "configured": any(c["kind"] == "plex" for c in conns)}


# ---------------------------------------------------------------- connections

def _public(conn: dict) -> dict:
    key = conn.get("api_key") or ""
    return {**conn, "api_key": None, "has_key": bool(key), "key_hint": ("…" + key[-4:]) if len(key) > 8 else ""}


@router.get("/connections")
async def list_connections():
    return [_public(c) for c in await db.fetchall("SELECT * FROM connection ORDER BY kind, id")]


def _validate(body: dict, partial=False) -> dict:
    out = {}
    if not partial or "kind" in body:
        if body.get("kind") not in KINDS:
            raise HTTPException(422, f"kind must be one of {', '.join(KINDS)}")
        out["kind"] = body["kind"]
    if not partial or "url" in body:
        url = (body.get("url") or "").strip().rstrip("/")
        if not url.startswith(("http://", "https://")):
            raise HTTPException(422, "URL must start with http:// or https://")
        out["url"] = url
    if "name" in body or not partial:
        out["name"] = (body.get("name") or "").strip() or (body.get("kind") or "").capitalize()
    if body.get("api_key"):
        out["api_key"] = body["api_key"].strip()
    if "enabled" in body:
        out["enabled"] = int(bool(body["enabled"]))
    return out


async def _test(conn: dict) -> dict:
    try:
        version = await client_for(conn).test()
        result = {"status": "ok", "message": version}
    except ServiceError as exc:
        result = {"status": "error", "message": str(exc)}
    except Exception as exc:  # noqa: BLE001
        result = {"status": "error", "message": f"{type(exc).__name__}: {exc}"}
    return result


@router.post("/connections/test")
async def test_unsaved(body: dict = Body()):
    conn = _validate(body)
    if not conn.get("api_key") and body.get("id"):
        saved = await db.fetchone("SELECT api_key FROM connection WHERE id=?", (body["id"],))
        conn["api_key"] = saved["api_key"] if saved else ""
    return await _test(conn)


@router.post("/connections")
async def create_connection(body: dict = Body()):
    conn = _validate(body)
    result = await _test(conn)
    cid = await db.execute(
        "INSERT INTO connection(kind,name,url,api_key,enabled,status,status_message,checked_at) "
        "VALUES (?,?,?,?,?,?,?,datetime('now'))",
        (conn["kind"], conn["name"], conn["url"], conn.get("api_key", ""), conn.get("enabled", 1),
         result["status"], result["message"]))
    await events.log(conn["kind"], f"Added connection {conn['name']} ({conn['url']}) – {result['message']}",
                     level="success" if result["status"] == "ok" else "warning")
    events.connections_changed()
    await _after_connection_change(conn["kind"], result)
    return _public(await db.fetchone("SELECT * FROM connection WHERE id=?", (cid,)))


@router.put("/connections/{cid}")
async def update_connection(cid: int, body: dict = Body()):
    current = await db.fetchone("SELECT * FROM connection WHERE id=?", (cid,))
    if not current:
        raise HTTPException(404, "Connection not found")
    changes = _validate({**body, "kind": current["kind"]}, partial=True)
    changes.pop("kind", None)
    merged = {**current, **changes}
    result = await _test(merged)
    merged.update(status=result["status"], status_message=result["message"])
    await db.execute("UPDATE connection SET name=?, url=?, api_key=?, enabled=?, status=?, status_message=?, "
                     "checked_at=datetime('now') WHERE id=?",
                     (merged["name"], merged["url"], merged["api_key"], merged["enabled"], merged["status"],
                      merged["status_message"], cid))
    await events.log(current["kind"], f"Updated connection {merged['name']} – {result['message']}",
                     level="success" if result["status"] == "ok" else "warning")
    events.connections_changed()
    await _after_connection_change(current["kind"], result)
    return _public(merged)


async def _after_connection_change(kind, result):
    if result["status"] != "ok":
        return
    if kind == "plex":
        await jobs.start("sync", "Library sync", library.full_sync)
    elif kind in ("radarr", "sonarr"):
        await jobs.start("link", "Link Radarr/Sonarr", library.link_job)


@router.post("/connections/{cid}/test")
async def test_connection(cid: int):
    conn = await db.fetchone("SELECT * FROM connection WHERE id=?", (cid,))
    if not conn:
        raise HTTPException(404, "Connection not found")
    result = await _test(conn)
    await db.execute("UPDATE connection SET status=?, status_message=?, checked_at=datetime('now') WHERE id=?",
                     (result["status"], result["message"], cid))
    await events.log(conn["kind"], f"Tested {conn['name']}: {result['message']}",
                     level="success" if result["status"] == "ok" else "error")
    events.connections_changed()
    return result


@router.delete("/connections/{cid}")
async def delete_connection(cid: int):
    conn = await db.fetchone("SELECT * FROM connection WHERE id=?", (cid,))
    if conn:
        await db.execute("DELETE FROM connection WHERE id=?", (cid,))
        await db.execute("DELETE FROM arr_item WHERE conn_id=?", (cid,))
        await events.log(conn["kind"], f"Removed connection {conn['name']}", level="warning")
        events.connections_changed()
    return {"ok": True}


# ---------------------------------------------------------------- settings

@router.get("/settings")
async def get_settings():
    return await db.all_settings()


@router.get("/settings/detect-mappings")
async def detect_mappings():
    from . import pathdetect
    return await pathdetect.detect()


@router.put("/settings")
async def put_settings(body: dict = Body()):
    allowed = set(db.DEFAULT_SETTINGS)
    before = await db.all_settings()
    for key, value in body.items():
        if key not in allowed:
            raise HTTPException(422, f"Unknown setting {key}")
        if key == "path_mappings":
            value = [{"from": m["from"].strip(), "to": m["to"].strip()} for m in value
                     if m.get("from", "").strip() and m.get("to", "").strip()]
        if key == "plex_excluded_sections":
            value = sorted({str(v) for v in value})
        if key == "curate":
            import re as _re
            for k in ("window_start", "window_end"):
                if k in value and not _re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(value[k])):
                    raise HTTPException(422, f"{k} must be HH:MM")
        if key == "shrink":
            value = {**(await db.get_setting("shrink") or {}), **value}
            value["vmaf"] = max(90.0, min(99.0, float(value.get("vmaf", 95))))
            if value.get("encoder") not in (None, "libsvtav1", "av1_qsv"):
                raise HTTPException(422, "encoder must be libsvtav1 or av1_qsv")
            value.pop("crf", None)
            value.pop("ssim", None)
            value["preset"] = max(2, min(12, int(value.get("preset", 6))))
            value["keep_days"] = max(0, min(60, int(value.get("keep_days", 7))))
            value["min_saving_pct"] = max(5, min(80, int(value.get("min_saving_pct", 25))))
            value["tests_per_night"] = max(0, min(200, int(value.get("tests_per_night", 10))))
        if key == "curate" and "better_per_night" in value:
            value["better_per_night"] = max(0, min(200, int(value["better_per_night"])))
        if key == "log_retention_days":
            value = max(1, min(365, int(value)))
        if key == "subtitle_languages":
            value = [v.strip().lower() for v in value if v.strip()]
        await db.set_setting(key, value)
    after = await db.all_settings()
    await events.log("curatarr", "Settings saved: " + ", ".join(body), level="success")
    events.publish("settings", {})
    if after["plex_excluded_sections"] != before["plex_excluded_sections"] and await library.plex_connection():
        await jobs.start("sync", "Library sync", library.full_sync)
    elif after["path_mappings"] != before["path_mappings"] and after["path_mappings"]:
        await jobs.start("scan", "File scan", lambda job: scanner.scan(job, retry_missing=True))
    return after


# ---------------------------------------------------------------- library

def _decode(row: dict, *keys):
    for k in keys:
        if k in row and isinstance(row[k], str):
            row[k] = json.loads(row[k]) if row[k] else None
    return row


def _missing_condition(langs, alias="mf"):
    if not langs:
        return "0"
    parts = [f"instr({alias}.sub_langs, ',{l},')=0" for l in langs if l.isalpha()]
    return "(" + " OR ".join(parts) + ")" if parts else "0"


FILTERS = {
    "missing_subs": "missing_subs>0", "not_scanned": "not_scanned>0", "hdr": "hdr>0", "av1": "av1>0",
    "not_av1": "av1=0", "plex_unmatched": "plex_matched=0", "no_arr": "arr_id IS NULL",
    "unmonitored": "arr_monitored=0",
    "missing_meta": "missing_meta=1",
    "cf_below": "cf_below=1",
    "final": "final_state IS NOT NULL", "not_final": "final_state IS NULL", "final_changed": "final_state='changed'",
}


def _track_conditions(hdr, codec, res, audio, alang, slang):
    """Conditions on a media_file row aliased mf, with their parameters."""
    conds, params = [], []
    if hdr:
        if hdr == "HDR":
            conds.append("mf.dynamic_range IS NOT NULL AND mf.dynamic_range<>'SDR'")
        elif hdr == "DV":
            conds.append("mf.dynamic_range LIKE 'DV%'")
        else:
            conds.append("mf.dynamic_range=?")
            params.append(hdr)
    for col, val in (("video_codec", codec), ("resolution", res), ("audio_best", audio)):
        if val:
            conds.append(f"mf.{col}=?")
            params.append(val)
    for col, val in (("audio_langs", alang), ("sub_all_langs", slang)):
        if val:
            if val.startswith("!"):
                conds.append(f"instr(mf.{col}, ?)=0")
                params.append(f",{val[1:]},")
            else:
                conds.append(f"instr(mf.{col}, ?)>0")
                params.append(f",{val},")
    return conds, params


SORTS = {"title": "title COLLATE NOCASE", "year": "year", "added": "added_at", "size": "size",
         "rating": "rating", "audience": "audience_rating", "cf": "cf_score"}


@router.get("/items")
async def list_items(kind: str = "movie", q: str = "", filter: str = "", sort: str = "title",
                     desc: bool = False, offset: int = Query(0, ge=0), limit: int = Query(60, ge=1, le=500),
                     hdr: str = "", codec: str = "", res: str = "", audio: str = "", alang: str = "", slang: str = ""):
    if kind not in ("movie", "show"):
        raise HTTPException(422, "kind must be movie or show")
    langs = await db.get_setting("subtitle_languages") or []
    missing = _missing_condition(langs)
    conds, cparams = _track_conditions(hdr, codec, res, audio, alang, slang)
    ratings = """i.arr_cf_score AS cf_score, i.arr_cf_min AS cf_min, i.arr_cf_cutoff AS cf_cutoff,
                 CASE WHEN i.arr_cf_cutoff IS NOT NULL AND coalesce(i.arr_cf_min, i.arr_cf_score) < i.arr_cf_cutoff
                      THEN 1 ELSE 0 END AS cf_below,
                 CAST(json_extract(i.meta,'$.rating') AS REAL) AS rating,
                 CAST(json_extract(i.meta,'$.audience_rating') AS REAL) AS audience_rating,
                 json_extract(i.meta,'$.rating_source') AS rating_source,
                 json_extract(i.meta,'$.audience_rating_source') AS audience_rating_source,"""
    if kind == "movie":
        track_where = (" AND EXISTS (SELECT 1 FROM media_file mf WHERE mf.item_id=i.id AND " + " AND ".join(conds) + ")") if conds else ""
        base = f"""
            SELECT i.id, i.kind, i.title, i.year, i.plex_thumb, i.plex_matched, i.arr_id, i.arr_monitored,
                   i.arr_quality, i.added_at, mf.video, mf.sub_langs, mf.probe_status, mf.size AS size,
                   mf.container, mf.dynamic_range, mf.video_codec, mf.resolution, mf.audio_best,
                   mf.audio_langs, mf.sub_all_langs, {ratings}
                   (SELECT count(*) FROM media_file x WHERE x.item_id=i.id) AS file_count,
                   CASE WHEN coalesce(i.summary,'')='' OR i.year IS NULL OR json_extract(i.meta,'$.genres') IS NULL
                        OR i.plex_thumb IS NULL THEN 1 ELSE 0 END AS missing_meta,
                   CASE WHEN mf.id IS NULL THEN 0 ELSE {missing} END AS missing_subs,
                   CASE WHEN mf.probe_status IS NULL OR mf.probe_status<>'ok' THEN 1 ELSE 0 END AS not_scanned,
                   CASE WHEN mf.dynamic_range IS NOT NULL AND mf.dynamic_range<>'SDR' THEN 1 ELSE 0 END AS hdr,
                   CASE WHEN mf.video_codec='AV1' THEN 1 ELSE 0 END AS av1,
                   (SELECT fl.state FROM final_lock fl WHERE fl.item_id=i.id) AS final_state
            FROM item i
            LEFT JOIN media_file mf ON mf.id=(SELECT min(id) FROM media_file WHERE item_id=i.id)
            WHERE i.kind='movie'{track_where}"""
    else:
        track_where = (" AND EXISTS (SELECT 1 FROM item e JOIN media_file mf ON mf.item_id=e.id WHERE e.parent_id=i.id AND "
                       + " AND ".join(conds) + ")") if conds else ""
        base = f"""
            SELECT i.id, i.kind, i.title, i.year, i.plex_thumb, i.plex_matched, i.arr_id, i.arr_monitored,
                   i.added_at, NULL AS video, NULL AS sub_langs, NULL AS probe_status, {ratings}
                   (SELECT group_concat(DISTINCT mf.dynamic_range) FROM item e JOIN media_file mf ON mf.item_id=e.id
                     WHERE e.parent_id=i.id AND mf.dynamic_range<>'SDR') AS dynamic_range,
                   (SELECT mf.video_codec FROM item e JOIN media_file mf ON mf.item_id=e.id WHERE e.parent_id=i.id
                     GROUP BY mf.video_codec ORDER BY count(*) DESC LIMIT 1) AS video_codec,
                   (SELECT mf.resolution FROM item e JOIN media_file mf ON mf.item_id=e.id WHERE e.parent_id=i.id
                     GROUP BY mf.resolution ORDER BY count(*) DESC LIMIT 1) AS resolution,
                   CASE WHEN coalesce(i.summary,'')='' OR i.year IS NULL OR json_extract(i.meta,'$.genres') IS NULL
                        OR i.plex_thumb IS NULL THEN 1 ELSE 0 END AS missing_meta,
                   (SELECT coalesce(sum(mf.size),0) FROM item e JOIN media_file mf ON mf.item_id=e.id
                     WHERE e.parent_id=i.id) AS size,
                   (SELECT count(*) FROM item e WHERE e.parent_id=i.id) AS episode_count,
                   (SELECT count(*) FROM item e JOIN media_file mf ON mf.item_id=e.id
                     WHERE e.parent_id=i.id AND {missing}) AS missing_subs,
                   (SELECT count(*) FROM item e JOIN media_file mf ON mf.item_id=e.id
                     WHERE e.parent_id=i.id AND (mf.probe_status IS NULL OR mf.probe_status<>'ok')) AS not_scanned,
                   (SELECT count(*) FROM item e JOIN media_file mf ON mf.item_id=e.id
                     WHERE e.parent_id=i.id AND mf.dynamic_range IS NOT NULL AND mf.dynamic_range<>'SDR') AS hdr,
                   (SELECT count(*) FROM item e JOIN media_file mf ON mf.item_id=e.id
                     WHERE e.parent_id=i.id AND mf.video_codec='AV1') AS av1,
                   (SELECT count(*) FROM item e JOIN final_lock fl ON fl.item_id=e.id WHERE e.parent_id=i.id) AS final_eps,
                   CASE WHEN (SELECT count(*) FROM item e WHERE e.parent_id=i.id) > 0 AND NOT EXISTS
                        (SELECT 1 FROM item e LEFT JOIN final_lock fl ON fl.item_id=e.id WHERE e.parent_id=i.id AND fl.item_id IS NULL)
                        THEN (CASE WHEN EXISTS (SELECT 1 FROM item e JOIN final_lock fl ON fl.item_id=e.id
                                                WHERE e.parent_id=i.id AND fl.state='changed') THEN 'changed' ELSE 'ok' END)
                        ELSE NULL END AS final_state
            FROM item i WHERE i.kind='show'{track_where}"""
    where, params = [], list(cparams)
    if q:
        where.append("title LIKE ?")
        params.append(f"%{q}%")
    for f in [f for f in filter.split(",") if f]:
        if f not in FILTERS:
            raise HTTPException(422, f"Unknown filter {f}")
        where.append(FILTERS[f])
    order = SORTS.get(sort)
    if not order:
        raise HTTPException(422, "Unknown sort")
    sql = f"SELECT * FROM ({base}) WHERE {' AND '.join(where) or '1'}"
    total = (await db.fetchone(f"SELECT count(*) AS n FROM ({sql})", tuple(params)))["n"]
    nulls = " NULLS LAST" if sort in ("rating", "audience", "year", "cf") else ""
    rows = await db.fetchall(f"{sql} ORDER BY {order} {'DESC' if desc else 'ASC'}{nulls}, id LIMIT ? OFFSET ?",
                             (*params, limit, offset))
    for r in rows:
        _decode(r, "video")
        r["sub_langs"] = [l for l in (r.get("sub_langs") or "").split(",") if l]
    return {"total": total, "items": rows, "languages": langs}


@router.get("/facets")
async def facets(kind: str = "movie"):
    """Values that exist in the library, with counts, for the filter menus."""
    from collections import Counter
    from . import standards
    join = ("JOIN item i ON i.id=mf.item_id AND i.kind='movie'" if kind == "movie"
            else "JOIN item i ON i.id=mf.item_id AND i.kind='episode'")
    rows = await db.fetchall(f"SELECT mf.dynamic_range, mf.video_codec, mf.resolution, mf.audio_best, mf.audio_langs, "
                             f"mf.sub_all_langs FROM media_file mf {join} WHERE mf.probe_status='ok'")
    c = {k: Counter() for k in ("hdr", "codec", "res", "audio", "alang", "slang")}
    for r in rows:
        c["hdr"][r["dynamic_range"]] += 1
        c["codec"][r["video_codec"]] += 1
        c["res"][r["resolution"]] += 1
        c["audio"][r["audio_best"]] += 1
        for l in (r["audio_langs"] or "").split(","):
            if l:
                c["alang"][l] += 1
        for l in (r["sub_all_langs"] or "").split(","):
            if l:
                c["slang"][l] += 1
    order = {"hdr": standards.HDR_ORDER, "audio": standards.AUDIO_RANK, "res": ["2160p", "1080p", "720p", "576p", "480p"]}

    def listing(key):
        items = [(v, n) for v, n in c[key].items() if v]
        pref = order.get(key)
        items.sort(key=lambda x: (pref.index(x[0]) if pref and x[0] in pref else 999, -x[1]))
        named = key in ("alang", "slang")
        return [{"value": v, "label": standards.language_name(v) if named else v, "count": n} for v, n in items]
    return {k: listing(k) for k in c}


@router.get("/stats")
async def stats():
    langs = await db.get_setting("subtitle_languages") or []
    missing = _missing_condition(langs)
    row = await db.fetchone(f"""
        SELECT (SELECT count(*) FROM item WHERE kind='movie') AS movies,
               (SELECT count(*) FROM item WHERE kind='show') AS shows,
               (SELECT count(*) FROM item WHERE kind='episode') AS episodes,
               (SELECT count(*) FROM media_file) AS files,
               (SELECT count(*) FROM media_file WHERE probe_status='ok') AS scanned,
               (SELECT count(*) FROM media_file WHERE probe_status='missing') AS unreachable,
               (SELECT count(*) FROM media_file mf WHERE probe_status='ok' AND {missing}) AS missing_subs,
               (SELECT count(*) FROM media_file WHERE json_extract(video,'$.codec')='av1') AS av1,
               (SELECT coalesce(sum(size),0) FROM media_file) AS bytes
    """)
    return row


async def _file_rows(item_id):
    from . import fixes, standards
    rows = await db.fetchall("SELECT * FROM media_file WHERE item_id=? ORDER BY id", (item_id,))
    for r in rows:
        _decode(r, "video", "audio", "subtitles", "sidecars")
        r["sub_langs"] = [l for l in (r.get("sub_langs") or "").split(",") if l]
        if r.get("probe_status") == "ok":
            # Older rows may lack standard names; add them on the fly.
            standards.normalise(r["video"], r["audio"], r["subtitles"], r["sidecars"])
            r["issues"] = standards.issues(r["video"], r["audio"], r["subtitles"], r["sidecars"], r.get("container"))
            r["color_fix"] = fixes.classify_color(r)
        else:
            r["issues"] = []
    return rows


@router.get("/items/{item_id}")
async def item_detail(item_id: int):
    item = await db.fetchone("SELECT * FROM item WHERE id=?", (item_id,))
    if not item:
        raise HTTPException(404, "Item not found")
    _decode(item, "meta")
    item["files"] = await _file_rows(item_id) if item["kind"] != "show" else []
    langs = await db.get_setting("subtitle_languages") or []
    item["languages"] = langs
    if item["kind"] == "show":
        eps = await db.fetchall("""
            SELECT e.id, e.title, e.season, e.episode, e.plex_thumb, mf.video, mf.audio, mf.sub_langs,
                   mf.probe_status, mf.size, mf.plex_path, (SELECT state FROM final_lock WHERE item_id=e.id) AS final_state
            FROM item e LEFT JOIN media_file mf ON mf.id=(SELECT min(id) FROM media_file WHERE item_id=e.id)
            WHERE e.parent_id=? ORDER BY e.season, e.episode""", (item_id,))
        for e in eps:
            _decode(e, "video", "audio")
            e["sub_langs"] = [l for l in (e.get("sub_langs") or "").split(",") if l]
        item["episodes"] = eps
    if item["parent_id"]:
        parent = await db.fetchone("SELECT id, title, year, plex_art, plex_thumb FROM item WHERE id=?",
                                   (item["parent_id"],))
        item["parent"] = parent
    fl = await db.fetchone("SELECT state, locked_at, note FROM final_lock WHERE item_id=?", (item_id,))
    item["final"] = fl
    conns = {c["kind"]: c for c in await db.fetchall("SELECT kind, url FROM connection WHERE enabled=1")}
    item["links"] = {k: v["url"] for k, v in conns.items()}
    return item


@router.get("/items/{item_id}/image")
async def item_image(item_id: int, type: str = "poster", w: int = Query(300, ge=50, le=1920)):
    item = await db.fetchone("SELECT plex_thumb, plex_art FROM item WHERE id=?", (item_id,))
    path = item and (item["plex_art"] if type == "art" else item["plex_thumb"])
    if not path:
        raise HTTPException(404, "No image")
    h = hashlib.sha1(f"{path}:{w}".encode()).hexdigest()
    cached = POSTER_CACHE / f"{h}.jpg"
    if not cached.exists():
        conn = await library.plex_connection()
        if not conn:
            raise HTTPException(404, "No Plex server configured")
        try:
            data = await client_for(conn).image(path, width=w, height=int(w * (9 / 16 if type == "art" else 1.5)))
        except ServiceError as exc:
            raise HTTPException(502, str(exc)) from exc
        POSTER_CACHE.mkdir(parents=True, exist_ok=True)
        cached.write_bytes(data)
    return Response(cached.read_bytes(), media_type="image/jpeg",
                    headers={"Cache-Control": "public, max-age=604800, immutable"})


# ---------------------------------------------------------------- jobs and activity

@router.get("/jobs")
async def list_jobs(limit: int = Query(30, le=200)):
    return await db.fetchall("SELECT * FROM job ORDER BY id DESC LIMIT ?", (limit,))


@router.post("/jobs/all/{action}")
async def control_all(action: str):
    fn = {"pause": jobs.pause_all, "resume": jobs.resume_all}.get(action)
    if not fn:
        raise HTTPException(404, "Unknown action")
    return {"jobs": await fn()}


@router.post("/jobs/{job_id}/{action}")
async def control_job(job_id: int, action: str):
    fn = {"pause": jobs.pause, "resume": jobs.resume, "stop": jobs.stop, "cancel": jobs.stop}.get(action)
    if not fn:
        raise HTTPException(404, "Unknown action")
    if not await fn(job_id):
        raise HTTPException(409, f"Can't {action} that job now")
    return {"ok": True}



@router.post("/sync")
async def start_sync():
    if not await library.plex_connection():
        raise HTTPException(409, "Add a Plex server under Settings first")
    return {"job_id": await jobs.start("sync", "Library sync", library.full_sync)}


@router.post("/scan")
async def start_scan(mode: str = "pending"):
    if mode not in ("pending", "verify", "force"):
        raise HTTPException(422, "mode must be pending, verify or force")
    title = {"pending": "File scan", "verify": "Verify all files", "force": "Read all files again"}[mode]
    return {"job_id": await jobs.start("scan", title, lambda job: scanner.scan(job, mode=mode, retry_missing=True))}


@router.post("/items/{item_id}/scan")
async def scan_item(item_id: int):
    item = await db.fetchone("SELECT id, title, kind FROM item WHERE id=?", (item_id,))
    if not item:
        raise HTTPException(404, "Item not found")
    ids = [item_id]
    if item["kind"] == "show":
        ids = [r["id"] for r in await db.fetchall("SELECT id FROM item WHERE parent_id=?", (item_id,))]
    job_id = await jobs.start(f"scan:{item_id}", f"Scan “{item['title']}”",
                              lambda job: scanner.scan(job, item_ids=ids, mode="force"), item_id=item_id)
    return {"job_id": job_id}


@router.get("/activity")
async def activity(item_id: int | None = None, before: int | None = None, limit: int = Query(100, le=500),
                   source: str | None = None, level: str | None = None, job_id: int | None = None):
    where, params = [], []
    if job_id is not None:
        where.append("job_id=?")
        params.append(job_id)
    if item_id is not None:
        child_ids = [r["id"] for r in await db.fetchall("SELECT id FROM item WHERE parent_id=?", (item_id,))]
        ids = [item_id, *child_ids]
        where.append(f"item_id IN ({','.join('?' * len(ids))})")
        params += ids
    if before:
        where.append("id<?")
        params.append(before)
    if source:
        where.append("source=?")
        params.append(source)
    if level:
        where.append("level=?")
        params.append(level)
    rows = await db.fetchall(f"SELECT * FROM activity WHERE {' AND '.join(where) or '1'} ORDER BY id DESC LIMIT ?",
                             (*params, limit))
    return [_decode(r, "detail") for r in rows]


# ---------------------------------------------------------------- webhooks from Radarr / Sonarr

@router.post("/webhooks/qbit-manage")
async def webhook_qbit_manage(body: dict | None = Body(None)):
    """qbit_manage removed or untagged torrents: see which files are no longer hard linked."""
    await events.log("qbit_manage", f"Notification received ({(body or {}).get('function') or (body or {}).get('event') or 'event'}) – checking hard links")
    return {"job_id": await jobs.start("hardlinks", "Check hard links", scanner.recheck_hardlinks)}


@router.post("/webhooks/muxarr")
async def webhook_muxarr(body: dict | None = Body(None)):
    """Muxarr → Settings → Notifications → Webhook: finished files are read again, failures recorded."""
    from . import muxarr
    return await muxarr.handle_webhook(body or {})


@router.get("/muxarr/failures")
async def muxarr_failures():
    from . import muxarr
    return {"failures": await muxarr.failures()}


@router.get("/muxarr/log")
async def muxarr_log(file: str):
    from . import muxarr
    return await muxarr.log_for(file)


@router.post("/webhooks/{kind}")
async def webhook(kind: str, body: dict = Body()):
    if kind not in ("radarr", "sonarr"):
        raise HTTPException(404, "Unknown webhook")
    event = body.get("eventType", "?")
    if event == "Test":
        await events.log(kind, f"Test webhook received from {kind.capitalize()}", level="success")
        return {"ok": True}
    title, item = None, None
    if kind == "radarr" and body.get("movie"):
        m = body["movie"]
        title = m.get("title")
        item = await db.fetchone("SELECT id FROM item WHERE kind='movie' AND tmdb_id=?", (str(m.get("tmdbId")),))
    if kind == "sonarr" and body.get("series"):
        s = body["series"]
        title = s.get("title")
        item = await db.fetchone("SELECT id FROM item WHERE kind='show' AND tvdb_id=?", (str(s.get("tvdbId")),))
    await events.log(kind, f"{kind.capitalize()}: {event}" + (f" – {title}" if title else ""),
                     item_id=item["id"] if item else None, detail={"eventType": event})
    # The new file reaches Curatarr through Plex's live notification once Plex has picked it up.
    if item:
        events.item_changed(item["id"])
    if event == "Download" and item:
        from . import damaged
        ids = [item["id"]]
        if kind == "sonarr":
            eps = [(e.get("seasonNumber"), e.get("episodeNumber")) for e in body.get("episodes") or []]
            ids = [r["id"] for s, e in eps for r in await db.fetchall(
                "SELECT id FROM item WHERE parent_id=? AND kind='episode' AND season=? AND episode=?", (item["id"], s, e))]
        await damaged.imported(ids)
    return {"ok": True}


# ---------------------------------------------------------------- curate

CURATE_REPLACES = ["subtitles_autofix", "subtitles_embedded_strip", "subtitles_cleanup", "fix_color", "hdr_details",
                   "muxarr_queue", "subtitles", "subtitles_embedded"]


@router.get("/curate")
async def curate_overview():
    from . import curate
    ov = await curate.overview()
    autos = {r["job_type"]: r for r in await db.fetchall("SELECT job_type, enabled, name FROM automation")}
    ov["automation"] = {"enabled": bool((autos.get("curate") or {}).get("enabled")),
                        "replaced_still_on": [autos[j]["name"] for j in CURATE_REPLACES if j in autos and autos[j]["enabled"]]}
    return ov


@router.post("/curate/run")
async def curate_run(body: dict | None = Body(None)):
    from . import curate
    only = (body or {}).get("item_ids")
    title = f"Curate {len(only)} title{'s' if len(only) != 1 else ''}" if only else "Curate"
    return {"job_id": await jobs.start("curate", title, lambda job: curate.run(job, only), exclusive=not only)}


@router.post("/curate/takeover")
async def curate_takeover(body: dict | None = Body(None)):
    """Turn Curate on and the separate automations it does the work of off (or back, with undo)."""
    undo = bool((body or {}).get("undo"))
    for jt in CURATE_REPLACES:
        await db.execute("UPDATE automation SET enabled=? WHERE job_type=?", (1 if undo else 0, jt))
    await db.execute("UPDATE automation SET enabled=? WHERE job_type='curate'", (0 if undo else 1,))
    cfg = await db.get_setting("curate") or {}
    await db.set_setting("curate", {**cfg, "enabled": not undo})
    await events.log("curatarr", "Curate is off; the separate automations are back on" if undo else
                     "Curate is on and does the work of the separate subtitle, colour, HDR and Muxarr automations, which are now off",
                     level="success")
    return {"ok": True}


@router.post("/curate/items/{item_id}/retry")
async def curate_retry(item_id: int):
    from . import curate
    await curate.retry(item_id)
    return {"job_id": await jobs.start("curate", "Curate 1 title", lambda job: curate.run(job, [item_id]), exclusive=False)}


@router.get("/items/{item_id}/curate")
async def item_curate(item_id: int):
    from . import curate
    return await curate.state(item_id)


# ---------------------------------------------------------------- logs

@router.get("/logs")
async def logs_read(level: str | None = None, source: str | None = None, job: int | None = None, q: str | None = None,
                    before: int | None = None, after: int | None = None, limit: int = 300):
    from . import logs
    return await logs.read(level, source, job, q, before, after, limit)


@router.get("/logs/facets")
async def logs_facets():
    from . import logs
    return {**await logs.facets(), "retention_days": await db.get_setting("log_retention_days") or 14}


@router.get("/logs/job/{job_id}")
async def logs_job(job_id: int):
    from . import logs
    return await logs.job_summary(job_id)


@router.get("/logs/download")
async def logs_download(level: str | None = None, source: str | None = None, job: int | None = None, q: str | None = None):
    from fastapi.responses import PlainTextResponse
    from . import logs
    name = f"curatarr-log{'-job' + str(job) if job else ''}.txt"
    return PlainTextResponse(await logs.text(level or "debug", source, job, q),
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ---------------------------------------------------------------- damaged files

@router.get("/fixes/damaged")
async def fixes_damaged():
    from . import damaged
    return await damaged.overview()


@router.post("/fixes/damaged/replace")
async def fixes_damaged_replace(body: dict | None = Body(None)):
    from . import damaged
    names = (body or {}).get("names")
    n = len(names) if names else None
    return {"job_id": await jobs.start("damaged", f"Replace {n} damaged file{'s' if n != 1 else ''}" if n else "Replace every damaged file",
                                       lambda job: damaged.replace_all(job, names), exclusive=False)}


@router.post("/fixes/damaged/dismiss")
async def fixes_damaged_dismiss(body: dict = Body()):
    from . import damaged
    if not body.get("file_name"):
        raise HTTPException(422, "file_name required")
    return await damaged.dismiss(body["file_name"], bool(body.get("undo")))


# ---------------------------------------------------------------- unmatched

@router.get("/unmatched")
async def unmatched(kind: str = "movie", ignored: bool = False):
    if kind not in ("movie", "show"):
        raise HTTPException(422, "kind must be movie or show")
    from . import unmatched as um
    return await um.summary(kind, include_ignored=ignored)


@router.post("/unmatched/ignore")
async def unmatched_ignore(body: dict = Body()):
    key, on = body.get("key"), body.get("ignored", True)
    if not key:
        raise HTTPException(422, "key required")
    if on:
        await db.execute("INSERT OR IGNORE INTO unmatched_ignore(key) VALUES (?)", (key,))
    else:
        await db.execute("DELETE FROM unmatched_ignore WHERE key=?", (key,))
    await events.log("curatarr", f"{'Ignored' if on else 'Restored'} unmatched finding {body.get('title') or key}")
    events.library_changed()
    return {"ok": True}


@router.post("/items/{item_id}/plex-refresh")
async def plex_refresh(item_id: int):
    item = await db.fetchone("SELECT plex_key, title FROM item WHERE id=?", (item_id,))
    conn = await library.plex_connection()
    if not item or not conn:
        raise HTTPException(404, "Item or Plex not found")
    try:
        await client_for(conn).request("PUT", f"/library/metadata/{item['plex_key']}/refresh", log=True,
                                       item_id=item_id, describe=f"Refresh metadata for “{item['title']}” in Plex")
    except ServiceError as exc:
        raise HTTPException(502, str(exc)) from exc
    return {"ok": True}


# ---------------------------------------------------------------- plex libraries

@router.get("/plex/sections")
async def plex_sections():
    conn = await library.plex_connection()
    if not conn:
        return []
    try:
        live = await client_for(conn).sections()
        sections = [{"key": str(s["key"]), "title": s.get("title"), "type": s.get("type"),
                     "locations": [l.get("path") for l in s.get("Location", []) or []]}
                    for s in live if s.get("type") in ("movie", "show")]
    except ServiceError:
        sections = await db.get_setting("plex_sections") or []
    excluded = set(map(str, await db.get_setting("plex_excluded_sections") or []))
    counts = {r["plex_section"]: r["n"] for r in await db.fetchall(
        "SELECT plex_section, count(*) AS n FROM item WHERE kind IN ('movie','show') GROUP BY plex_section")}
    return [{**s, "included": s["key"] not in excluded, "items": counts.get(s["key"], 0)} for s in sections]


# ---------------------------------------------------------------- metadata (writes to Plex)

async def _guarded(coro):
    try:
        return await coro
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except ServiceError as exc:
        raise HTTPException(502, str(exc)) from exc


@router.get("/items/{item_id}/metadata")
async def get_metadata(item_id: int):
    from . import metadata
    return await _guarded(metadata.read(item_id))


@router.put("/items/{item_id}/metadata")
async def put_metadata(item_id: int, body: dict = Body()):
    from . import metadata
    return await _guarded(metadata.write(item_id, body.get("changes") or {}, body.get("locks") or {}))


@router.get("/items/{item_id}/matches")
async def get_matches(item_id: int, title: str | None = None, year: int | None = None):
    from . import metadata
    return await _guarded(metadata.search_matches(item_id, title, year))


@router.get("/inbox")
async def get_inbox(fresh: bool = False):
    from . import inbox
    return await inbox.overview(fresh)


@router.post("/fixes/findings/dismiss")
async def dismiss_finding(body: dict = Body()):
    from . import inbox
    await db.execute("UPDATE title_finding SET dismissed=1 WHERE id=?", (int(body.get("id") or 0),))
    await db.commit()
    inbox.invalidate()
    return {"ok": True}


@router.get("/shrink")
async def shrink_overview():
    from . import shrink
    return await shrink.overview()


@router.post("/shrink/{file_id}/{action}")
async def shrink_action(file_id: int, action: str):
    from . import shrink
    if action == "now":
        f = await db.fetchone("SELECT plex_path, item_id FROM media_file WHERE id=?", (file_id,))
        if not f:
            raise HTTPException(404, "No such file")
        return {"job_id": await jobs.start(f"shrink:{file_id}", f"Shrink “{Path(f['plex_path']).name}”",
                                           lambda job: shrink.shrink_now(job, file_id), item_id=f["item_id"])}
    fn = {"approve": shrink.approve, "cancel": shrink.cancel, "undo": shrink.undo}.get(action)
    if not fn:
        raise HTTPException(404, "Unknown action")
    return await _guarded(fn(file_id))


@router.post("/shrink/test/{test_id}/use")
async def shrink_use_test(test_id: int):
    from . import shrink
    return await _guarded(shrink.use_test(test_id))


@router.get("/shrink/{file_id}/clip/{which}")
async def shrink_clip(file_id: int, which: str, test: int | None = None):
    from fastapi.responses import FileResponse
    from . import shrink
    if not re.fullmatch(r"(orig|av1)[0-2]?", which):
        raise HTTPException(404, "No such clip")
    p = shrink.clip_dir(file_id, test) / f"{which}.mp4"
    if not p.exists():
        raise HTTPException(404, "No clip – test the title again")
    return FileResponse(p, media_type="video/mp4")


@router.post("/shrink/gpu-check")
async def shrink_gpu_check():
    from . import shrink
    return await shrink.gpu_status(fresh=True)


@router.get("/shrink/gpu")
async def shrink_gpu():
    from . import shrink
    return await shrink.gpu_status()


@router.post("/items/{item_id}/shrink/test")
async def shrink_test_now(item_id: int, body: dict | None = Body(None)):
    from . import shrink
    season = (body or {}).get("season")
    file_ids = (body or {}).get("file_ids")
    drop = bool((body or {}).get("drop_dynamic"))
    override = (body or {}).get("settings") or None
    if override:
        try:
            shrink.test_settings(await shrink.settings(), override)
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, str(exc))
    ok, why = await shrink.ready()
    if not ok:
        raise HTTPException(409, why)
    it = await db.fetchone("SELECT title FROM item WHERE id=?", (item_id,))
    return {"job_id": await jobs.start(f"shrink-test:{item_id}:{season}:{file_ids}:{drop}:{json.dumps(override, sort_keys=True)}", f"Test shrinking “{(it or {}).get('title')}”",
                                       lambda job: shrink.test_now(job, item_id, season, file_ids, drop, override), item_id=item_id)}


@router.get("/items/{item_id}/shrink")
async def shrink_item(item_id: int):
    from . import shrink
    return await _guarded(shrink.for_item(item_id))


@router.put("/items/{item_id}/shrink")
@router.post("/items/{item_id}/shrink")
async def shrink_item_pref(item_id: int, body: dict = Body()):
    from . import shrink
    await shrink.set_pref(item_id, body.get("mode"), body.get("season"))
    return {"ok": True}


@router.get("/items/{item_id}/posters")
async def posters_where(item_id: int):
    from . import posterizarr
    return await _guarded(posterizarr.locate(item_id))


@router.post("/items/{item_id}/posters/search")
async def posters_search(item_id: int, body: dict = Body()):
    from . import posterizarr
    return await _guarded(posterizarr.search(item_id, str(body.get("file") or "poster.jpg")))


@router.post("/items/{item_id}/posters/replace")
async def posters_replace(item_id: int, body: dict = Body()):
    from . import posterizarr
    return await _guarded(posterizarr.replace(item_id, str(body.get("file") or "poster.jpg"), str(body.get("url") or ""),
                                              bool(body.get("styled", True))))


@router.get("/posterizarr/image")
async def posterizarr_image(path: str):
    from fastapi import Response
    from . import posterizarr
    data, ctype = await _guarded(posterizarr.image(path))
    return Response(content=data, media_type=ctype, headers={"Cache-Control": "private, max-age=86400"})


@router.post("/fixes/better/{item_id}/grab")
async def better_grab(item_id: int):
    from . import better
    return {"job_id": await _guarded(better.grab(item_id))}


@router.get("/items/{item_id}/better")
async def better_get(item_id: int):
    from . import better, curate, locks
    pref = await better.prefs()
    it = await db.fetchone("SELECT kind FROM item WHERE id=?", (item_id,))
    seasons = []
    if it and it["kind"] == "show":
        for r in await db.fetchall("SELECT season, count(*) AS n, sum(fl.item_id IS NOT NULL) AS locked FROM item e "
                                   "LEFT JOIN final_lock fl ON fl.item_id=e.id WHERE e.parent_id=? AND e.kind='episode' "
                                   "GROUP BY season ORDER BY season", (item_id,)):
            seasons.append({"season": r["season"], "mode": pref.get((item_id, r["season"])), "episodes": r["n"], "locked": r["locked"]})
    row = await db.fetchone("SELECT checked_at, found FROM better_check WHERE item_id=?", (item_id,))
    return {"mode": pref.get((item_id, -1)), "general": bool((await curate.settings()).get("better_search")),
            "locked": await locks.is_locked(item_id), "seasons": seasons,
            "checked_at": row and row["checked_at"], "found": bool(row and row["found"])}


@router.put("/items/{item_id}/better")
async def better_put(item_id: int, body: dict = Body()):
    from . import better
    await better.set_pref(item_id, body.get("mode"), body.get("season"))
    return {"ok": True}


@router.post("/items/{item_id}/better")
async def better_check_now(item_id: int):
    """Search for a better release for one title now."""
    from . import better
    codes = {r["code"] for r in await db.fetchall("SELECT code FROM title_finding WHERE item_id=? AND code LIKE 'quality:%'", (item_id,))}
    return {"found": await _guarded(better.check(item_id, codes or {"quality:low-bitrate"}))}


@router.post("/items/{item_id}/check")
async def check_item(item_id: int):
    """Run the track and quality checks on one title now."""
    from . import checks
    return await _guarded(checks.check_title(item_id))


@router.post("/items/{item_id}/match-arr")
async def post_match_arr(item_id: int, body: dict = Body()):
    from . import metadata
    return await _guarded(metadata.match_to_arr(item_id, body))


@router.post("/unmatched/fix-wrong")
async def unmatched_fix_wrong(kind: str = "movie"):
    from . import unmatched as um
    if kind not in ("movie", "show"):
        raise HTTPException(422, "kind must be movie or show")
    return {"job_id": await jobs.start("plex-match", f"Match wrong {'movies' if kind == 'movie' else 'series'} to "
                                       f"{'Radarr' if kind == 'movie' else 'Sonarr'}", lambda job: um.fix_all_wrong(job, kind))}


@router.post("/items/{item_id}/match")
async def post_match(item_id: int, body: dict = Body()):
    from . import metadata
    if not body.get("guid") or not body.get("name"):
        raise HTTPException(422, "guid and name required")
    return await _guarded(metadata.apply_match(item_id, body["guid"], body["name"], body.get("year")))


# ---------------------------------------------------------------- file fixes

@router.get("/fixes/color")
async def fixes_color(status: str | None = None):
    from . import fixes
    return await fixes.color_overview(status)


# ---------------------------------------------------------------- clean-up rules

@router.get("/cleanup")
async def cleanup_overview():
    from . import cleanup
    return await cleanup.overview()


@router.post("/cleanup/preview")
async def cleanup_preview(body: dict = Body()):
    from . import cleanup
    return await cleanup.preview(body)


@router.post("/cleanup/rules")
async def cleanup_save(body: dict = Body()):
    from . import cleanup
    return await cleanup.save(body)


@router.delete("/cleanup/rules/{rule_id}")
async def cleanup_delete(rule_id: int):
    from . import cleanup
    await cleanup.delete_rule(rule_id)
    return {"ok": True}


@router.get("/cleanup/rules/{rule_id}")
async def cleanup_queue(rule_id: int):
    from . import cleanup
    try:
        return await cleanup.queue(rule_id)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e


@router.post("/cleanup/rules/{rule_id}/run")
async def cleanup_run(rule_id: int):
    from . import cleanup
    return {"job_id": await jobs.start(f"cleanup:{rule_id}", "Clean-up rule", lambda job: cleanup.run(job, rule_id))}


@router.post("/cleanup/rules/{rule_id}/remove")
async def cleanup_remove(rule_id: int, body: dict = Body()):
    from . import cleanup
    ids = [int(i) for i in body.get("item_ids") or []]
    if not ids:
        raise HTTPException(422, "item_ids required")
    return {"job_id": await jobs.start(f"cleanup-now:{rule_id}", f"Remove {len(ids)} title{'s' if len(ids) != 1 else ''}",
                                       lambda job: cleanup.remove_now(rule_id, ids, job, body.get("action"), body.get("list_exclusion")))}


@router.post("/cleanup/keep")
async def cleanup_keep(body: dict = Body()):
    from . import cleanup
    await cleanup.keep(int(body["item_id"]), body.get("rule_id"), bool(body.get("keep", True)), body.get("note"))
    return {"ok": True}


@router.get("/cleanup/history")
async def cleanup_history():
    from . import cleanup
    return {"history": await cleanup.history()}


@router.get("/fixes/subtitles")
async def fixes_subtitles(kind: str | None = None, lang: str | None = None):
    from . import subproblems
    return await subproblems.overview(kind, lang)


@router.post("/fixes/subtitles/bazarr")
async def fixes_subtitles_bazarr(kind: str, lang: str | None = None):
    from . import subproblems
    if kind not in ("missing", "poor"):
        raise HTTPException(422, "kind must be missing or poor")
    what = "missing" if kind == "missing" else "poor"
    return {"job_id": await jobs.start("bazarr-batch", f"Search Bazarr for every {what} {(lang or '').upper()} subtitle".replace("  ", " "),
                                       lambda job: subproblems.bazarr_all(job, kind, lang))}


@router.post("/fixes/color/remux")
async def fixes_color_remux(body: dict = Body()):
    from . import fixes
    ids = body.get("file_ids")
    title = f"Colour remux of {len(ids)} file{'s' if len(ids) != 1 else ''}" if ids else "Colour remux of every file that needs it"
    return {"job_id": await jobs.start("fix:color", title, lambda job: fixes.remux_color(job, ids))}


@router.post("/fixes/color/apply")
async def fixes_color_apply(body: dict = Body()):
    from . import fixes
    ids = body.get("file_ids")
    if ids is not None and not isinstance(ids, list):
        raise HTTPException(422, "file_ids must be a list")
    title = f"Set colour info on {len(ids)} file{'s' if len(ids) != 1 else ''}" if ids else "Set colour info on all fixable files"
    return {"job_id": await jobs.start("fix:color", title, lambda job: fixes.apply_color(job, ids))}


@router.post("/fixes/color/rescan")
async def fixes_color_rescan():
    from . import fixes
    return {"job_id": await jobs.start("fix:color-rescan", "Read colour info", fixes.rescan_for_color)}


@router.post("/hardlinks/recheck")
async def hardlinks_recheck():
    return {"job_id": await jobs.start("hardlinks", "Check hard links", scanner.recheck_hardlinks)}


# ---------------------------------------------------------------- muxarr

@router.post("/items/{item_id}/muxarr")
async def item_muxarr(item_id: int):
    from . import muxarr
    item = await db.fetchone("SELECT id, title FROM item WHERE id=?", (item_id,))
    if not item:
        raise HTTPException(404, "Item not found")
    if not await library.connections("muxarr"):
        raise HTTPException(409, "Add Muxarr under Settings → Connections first")
    return {"job_id": await jobs.start(f"muxarr:{item_id}", f"Muxarr “{item['title']}”",
                                       lambda job: muxarr.run_for_item(job, item_id), item_id=item_id)}


# ---------------------------------------------------------------- automations

@router.get("/automations")
async def list_automations():
    from . import automations
    rows = await automations.all_rows()
    curate_on = any(r["job_type"] == "curate" and r["enabled"] for r in rows)
    return {"automations": rows, "job_types": automations.catalog(),
            "handled_by_curate": CURATE_REPLACES if curate_on else []}


def _automation_body(body):
    from . import automations
    jt = body.get("job_type")
    if jt not in {c["id"] for c in automations.catalog()}:
        raise HTTPException(422, "Unknown job type")
    try:
        schedule = automations.validate_schedule(body.get("schedule") or {})
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    return jt, schedule


@router.post("/automations")
async def create_automation(body: dict = Body()):
    from datetime import datetime
    from . import automations
    jt, schedule = _automation_body(body)
    name = (body.get("name") or "").strip() or next(c["label"] for c in automations.catalog() if c["id"] == jt)
    await db.execute("INSERT INTO automation(name, job_type, schedule, enabled, next_run) VALUES (?,?,?,?,?)",
                     (name, jt, json.dumps(schedule), int(body.get("enabled", True)),
                      automations.next_run(schedule, datetime.now()).isoformat(timespec="minutes")))
    await events.log("curatarr", f"Automation “{name}” created", level="success")
    events.publish("automations", {})
    return {"ok": True}


@router.put("/automations/{aid}")
async def update_automation(aid: int, body: dict = Body()):
    from datetime import datetime
    from . import automations
    row = await db.fetchone("SELECT * FROM automation WHERE id=?", (aid,))
    if not row:
        raise HTTPException(404, "Automation not found")
    jt, schedule = _automation_body({"job_type": row["job_type"], "schedule": json.loads(row["schedule"]), **body})
    name = (body.get("name") or row["name"]).strip()
    enabled = int(body.get("enabled", row["enabled"]))
    await db.execute("UPDATE automation SET name=?, job_type=?, schedule=?, enabled=?, next_run=? WHERE id=?",
                     (name, jt, json.dumps(schedule), enabled,
                      automations.next_run(schedule, datetime.now()).isoformat(timespec="minutes"), aid))
    await events.log("curatarr", f"Automation “{name}” {'enabled' if enabled else 'disabled' if 'enabled' in body else 'updated'}")
    events.publish("automations", {})
    return {"ok": True}


@router.delete("/automations/{aid}")
async def delete_automation(aid: int):
    row = await db.fetchone("SELECT name FROM automation WHERE id=?", (aid,))
    await db.execute("DELETE FROM automation WHERE id=?", (aid,))
    if row:
        await events.log("curatarr", f"Automation “{row['name']}” deleted", level="warning")
    events.publish("automations", {})
    return {"ok": True}


@router.post("/automations/{aid}/run")
async def run_automation(aid: int):
    from . import automations
    row = await db.fetchone("SELECT * FROM automation WHERE id=?", (aid,))
    if not row:
        raise HTTPException(404, "Automation not found")
    return {"job_id": await automations.run_now(row)}



@router.get("/calendar")
async def calendar(start: str, end: str):
    from datetime import datetime
    from . import automations
    try:
        s, e = datetime.fromisoformat(start), datetime.fromisoformat(end)
    except ValueError as exc:
        raise HTTPException(422, "start and end must be ISO dates") from exc
    if (e - s).days > 62:
        raise HTTPException(422, "range too long")
    return await automations.calendar(s, e)



@router.post("/plexmedia/refresh")
async def plexmedia_refresh():
    from . import plexmedia
    return {"job_id": await jobs.start("plexmedia", "Read media info from Plex", plexmedia.refresh_all)}


# ---------------------------------------------------------------- replace (interactive search)

@router.get("/items/{item_id}/replace")
async def replace_current(item_id: int):
    from . import replace
    return await _guarded(replace.current(item_id))


@router.get("/items/{item_id}/releases")
async def replace_search(item_id: int, season: int | None = None):
    from . import replace
    return await _guarded(replace.search(item_id, season))


@router.post("/items/{item_id}/releases/grab")
async def replace_grab(item_id: int, body: dict = Body()):
    from . import replace
    if not body.get("guid"):
        raise HTTPException(422, "guid required")
    return {"job_id": await _guarded(replace.grab(item_id, body["guid"]))}


# ---------------------------------------------------------------- player (Plex stream + Curatarr subtitles)

async def _player(coro):
    import httpx
    try:
        return await _guarded(coro)
    except RuntimeError as exc:
        raise HTTPException(502, str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"Could not reach Plex: {exc}") from exc


@router.post("/player/start")
async def player_start(body: dict = Body()):
    from . import player
    if not body.get("item_id"):
        raise HTTPException(422, "item_id required")
    return await _player(player.start(int(body["item_id"]), body.get("mode") or "direct", bool(body.get("hevc"))))


@router.post("/player/{sid}/timeline")
async def player_timeline(sid: str, body: dict = Body()):
    from . import player
    await _player(player.timeline(sid, float(body.get("time") or 0), body.get("state") or "playing",
                                  float(body["duration"]) if body.get("duration") else None))
    return {"ok": True}


@router.get("/player/{sid}/status")
async def player_status(sid: str):
    from . import player
    return await _player(player.status(sid))


@router.post("/player/{sid}/stop")
async def player_stop(sid: str, at: float | None = None):
    from . import player
    await player.stop(sid, position=at)
    return {"ok": True}


@router.get("/player/{sid}/{path:path}")
async def player_proxy(sid: str, path: str, request: Request):
    from . import player
    status_code, ctype, body = await _player(player.proxy(sid, path, request.url.query))
    if isinstance(body, bytes):
        return Response(body, status_code=status_code, media_type=ctype, headers={"Cache-Control": "no-store"})

    async def chunks():
        try:
            async for chunk in body.aiter_raw():
                yield chunk
        finally:
            await body.aclose()
    headers = {k: v for k, v in body.headers.items() if k.lower() in ("content-length",)}
    return StreamingResponse(chunks(), status_code=status_code, media_type=ctype, headers=headers)


@router.get("/items/{item_id}/subtitles/sources")
async def subtitle_sources(item_id: int):
    from . import player
    return await player.subtitle_sources(item_id)


@router.get("/items/{item_id}/subtitles/cues")
async def subtitle_cues(item_id: int, source: str):
    from . import player
    return await _guarded(player.subtitle_cues(item_id, source))


# ---------------------------------------------------------------- subtitles: inventory and grades

@router.get("/subtitles/overview")
async def subtitles_overview():
    from . import subtitles
    return await subtitles.overview()


@router.get("/subtitles")
async def subtitles_list(band: str | None = None, issue: str | None = None, language: str | None = None,
                         q: str | None = None, sort: str = "score", auto: bool = False, approved: bool | None = None,
                         limit: int = 100, offset: int = 0):
    from . import subtitles
    bands = [b for b in (band or "").split(",") if b] or None
    return await subtitles.listing(bands=bands, issue=issue, language=language, q=q, sort=sort, auto=auto,
                                   approved=approved, limit=min(500, limit), offset=offset)


@router.post("/subtitles/{sub_id}/approve")
async def subtitle_approve(sub_id: int, body: dict = Body(default={})):
    from . import bazarr, subtitles
    res = await _guarded(subtitles.approve(sub_id, body.get("approved", True)))
    if body.get("approved", True):
        res["lock"] = await bazarr.lock_after_approval(sub_id)
    return res


@router.post("/items/{item_id}/subtitles/embedded")
async def item_subtitles_embedded(item_id: int):
    from . import subtitles
    return {"job_id": await jobs.start("subtitles_embedded", "Read embedded subtitles",
                                       lambda job: subtitles.read_embedded_job(job, item_id=item_id),
                                       item_id=item_id, exclusive=False)}


@router.post("/subtitles/analyse")
async def subtitles_analyse(mode: str = "pending"):
    from . import subtitles
    label = "Analyse all subtitles again" if mode == "all" else "Analyse subtitles"
    return {"job_id": await jobs.start("subtitles", label, lambda job: subtitles.analyse(job, mode=mode))}


@router.get("/items/{item_id}/subtitles")
async def item_subtitles(item_id: int):
    from . import bazarr, subtitles
    rows = await subtitles.for_item(item_id)
    # Bazarr's own score: embedded tracks count as 100 %, external files by Bazarr's history.
    scores: dict = {}
    item = await db.fetchone("SELECT kind FROM item WHERE id=?", (item_id,))
    if item and item["kind"] in ("movie", "episode"):
        try:
            scores = await asyncio.wait_for(bazarr.file_scores(item_id), timeout=8)
        except Exception:  # noqa: BLE001 - no Bazarr, not in Bazarr, or slow: just no column values
            scores = {}
    for r in rows:
        if r["kind"] == "embedded":
            r["bazarr_score"] = {"score": "100%", "embedded": True}
        else:
            r["bazarr_score"] = scores.get(r["ref"])
    return rows


@router.post("/items/{item_id}/subtitles/analyse")
async def item_subtitles_analyse(item_id: int):
    from . import subtitles
    return {"job_id": await jobs.start("subtitles", "Analyse subtitles", lambda job: subtitles.analyse(job, item_id=item_id),
                                       item_id=item_id, exclusive=False)}


# ---------------------------------------------------------------- Bazarr per title

async def _bazarr(coro):
    from .clients.base import ServiceError
    try:
        return await _guarded(coro)
    except ServiceError as exc:
        raise HTTPException(502, str(exc)) from exc


@router.get("/items/{item_id}/bazarr")
async def item_bazarr(item_id: int):
    from . import bazarr
    return await _bazarr(bazarr.status(item_id))


@router.post("/items/{item_id}/bazarr/lock")
async def item_bazarr_lock(item_id: int, body: dict = Body(default={})):
    from . import bazarr
    if body.get("locked", True):
        return await _bazarr(bazarr.lock(item_id, reason="locked by hand"))
    return await _bazarr(bazarr.unlock(item_id))


@router.post("/items/{item_id}/bazarr/search")
async def item_bazarr_search(item_id: int, body: dict = Body()):
    from . import bazarr
    if not body.get("language"):
        raise HTTPException(422, "language required")
    return await _bazarr(bazarr.auto_search(item_id, body["language"], hi=bool(body.get("hi")), forced=bool(body.get("forced"))))


@router.get("/items/{item_id}/bazarr/manual")
async def item_bazarr_manual(item_id: int):
    from . import bazarr
    return await _bazarr(bazarr.manual_search(item_id))


@router.post("/items/{item_id}/bazarr/manual")
async def item_bazarr_manual_download(item_id: int, body: dict = Body()):
    from . import bazarr
    if not body.get("provider") or not body.get("subtitle"):
        raise HTTPException(422, "provider and subtitle required")
    return await _bazarr(bazarr.manual_download(item_id, body))


# ---------------------------------------------------------------- subtitle slots, fixes and tools

@router.get("/items/{item_id}/subtitles/plan")
async def item_subtitle_plan(item_id: int):
    from . import subfix
    return await subfix.plan_for_item(item_id)


@router.post("/subtitles/{sub_id}/fix")
async def subtitle_fix(sub_id: int):
    from . import subfix
    row = await db.fetchone("SELECT item_id FROM subtitle WHERE id=?", (sub_id,))
    if not row:
        raise HTTPException(404, "Subtitle not found")
    return {"job_id": await jobs.start("subfix", "Clean and sync a subtitle", lambda job: subfix.propose(job, sub_id),
                                       item_id=row["item_id"], exclusive=False)}


@router.get("/items/{item_id}/subtitles/cleanup")
async def item_subtitle_cleanup(item_id: int):
    from . import subclean
    return await subclean.candidates(item_id)


@router.post("/items/{item_id}/subtitles/cleanup")
async def item_subtitle_cleanup_run(item_id: int, body: dict | None = None):
    from . import subclean
    ids = (body or {}).get("ids")
    return {"job_id": await jobs.start(f"subclean:{item_id}", "Remove extra subtitles",
                                       lambda job: subclean.remove(job, item_id, [int(i) for i in ids] if ids else None),
                                       item_id=item_id, exclusive=False)}


@router.get("/subtitles/proposals")
async def subtitle_proposals():
    from . import subauto
    return await subauto.to_review()


@router.post("/subtitles/autofix")
async def subtitle_autofix():
    from . import subauto
    return {"job_id": await jobs.start("subauto", "Clean & sync subtitles", subauto.run)}


@router.get("/subtitles/autofix")
async def subtitle_autofix_state():
    from . import subauto
    return {"settings": await subauto._settings(), "paused": await subauto.paused(),
            "test": await db.get_setting("subtitle_autofix_dryrun"), "saved": await subauto.saved_automatically()}


@router.post("/subtitles/autofix/undo-all")
async def subtitle_autofix_undo_all():
    from . import subauto
    return {"job_id": await jobs.start("subauto", "Undo every automatic Clean & sync save", subauto.undo_all)}


@router.post("/subtitles/autofix/test")
async def subtitle_autofix_test(limit: int = 200):
    from . import subauto
    return {"job_id": await jobs.start("subauto", f"Test Clean & sync on {limit} subtitles (nothing is saved)",
                                       lambda job: subauto.run(job, dry=True, limit=limit))}


@router.post("/subtitles/autofix/resume")
async def subtitle_autofix_resume():
    from . import subauto
    return await subauto.resume()


@router.get("/items/{item_id}/subtitles/translate")
async def item_translate_candidates(item_id: int):
    from . import subtrans
    return {"candidates": await subtrans.candidates(item_id), "configured": bool(await library.connections("lingarr"))}


@router.post("/items/{item_id}/subtitles/translate")
async def item_translate(item_id: int, body: dict = Body()):
    from . import subtrans
    if not await library.connections("lingarr"):
        raise HTTPException(409, "No Lingarr configured. Add it under Settings → Connections.")
    source_id, target = int(body["source_id"]), str(body["target"])
    return {"job_id": await jobs.start(f"translate:{item_id}:{target}", "Translate subtitle (Lingarr)",
                                       lambda job: subtrans.translate(job, item_id, source_id, target),
                                       item_id=item_id, exclusive=False)}


@router.get("/subtitles/translate")
async def translate_overview():
    from . import subtrans
    return await subtrans.overview()


@router.get("/items/{item_id}/subtitles/embedded-strip")
async def item_embedded_strip(item_id: int):
    from . import subembed
    return {"files": await subembed.candidates(item_id), "history": await subembed.history(item_id)}


@router.post("/items/{item_id}/subtitles/embedded-strip")
async def item_embedded_strip_run(item_id: int):
    from . import subembed
    return {"job_id": await jobs.start(f"strip:{item_id}", "Remove embedded subtitles",
                                       lambda job: subembed.strip(job, item_id), item_id=item_id)}


@router.get("/subtitles/embedded-strip")
async def embedded_strip_overview():
    from . import subembed
    return await subembed.overview()


@router.post("/subtitles/embedded-strip")
async def embedded_strip_all():
    from . import subembed
    return {"job_id": await jobs.start("strip", "Remove replaced embedded subtitles", subembed.strip_all)}


@router.get("/items/{item_id}/final")
async def item_final(item_id: int):
    from . import final
    try:
        return await final.checklist(item_id)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e


@router.post("/items/{item_id}/final")
async def item_final_set(item_id: int, body: dict = Body()):
    from . import final
    try:
        return await (final.lock(item_id) if body.get("locked", True) else final.unlock(item_id))
    except LookupError as e:
        raise HTTPException(409, str(e)) from e
    except ServiceError as e:
        raise HTTPException(502, str(e)) from e


@router.post("/items/{item_id}/final/episodes")
async def item_final_series(item_id: int, body: dict | None = None):
    from . import final
    only_done = (body or {}).get("only_done", True)
    return {"job_id": await jobs.start(f"final:{item_id}", "Lock episodes as final",
                                       lambda job: final.lock_series(job, item_id, only_done), item_id=item_id)}


@router.get("/subtitles/cleanup")
async def subtitle_cleanup_overview():
    from . import subclean
    return await subclean.overview()


@router.post("/subtitles/cleanup")
async def subtitle_cleanup_all():
    from . import subclean
    return {"job_id": await jobs.start("subclean", "Remove extra subtitles", subclean.remove_all)}


@router.post("/subtitles/trash/{trash_id}/restore")
async def subtitle_trash_restore(trash_id: int):
    from . import subclean
    try:
        return await subclean.restore(trash_id)
    except LookupError as e:
        raise HTTPException(409, str(e)) from e


@router.get("/items/{item_id}/subtitles/proposals")
async def item_subtitle_proposals(item_id: int):
    from . import subfix
    return await subfix.proposals_for_item(item_id)


@router.post("/subfix/{fix_id}/timing")
async def subfix_timing(fix_id: int, choice: str):
    from . import subfix
    if choice not in ("this", "other"):
        raise HTTPException(400, "choice is this or other")
    fx = await db.fetchone("SELECT item_id FROM subfix WHERE id=?", (fix_id,))
    if not fx:
        raise HTTPException(404, "Proposal not found")
    return {"job_id": await jobs.start("subfix", "Pick the right subtitle timing", lambda job: subfix.choose_timing(job, fix_id, choice),
                                       item_id=fx["item_id"], exclusive=False)}


@router.post("/subfix/{fix_id}/{action}")
async def subfix_action(fix_id: int, action: str):
    from . import subfix
    fn = {"apply": subfix.apply, "reject": subfix.reject, "undo": subfix.undo}.get(action)
    if not fn:
        raise HTTPException(404, "Unknown action")
    return await _guarded(fn(fix_id))


@router.get("/tools")
async def tools_status():
    from . import subfix
    return subfix.tools()


@router.post("/tools/alass/install")
async def tools_install_alass():
    import httpx

    from . import subfix
    try:
        return await subfix.install_alass()
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(502, f"Could not install alass: {exc}") from exc


@router.post("/tools/subcleaner/install")
async def tools_install_subcleaner():
    import httpx

    from . import subfix
    try:
        return await subfix.install_subcleaner()
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"Could not download subcleaner from GitHub: {exc}") from exc
