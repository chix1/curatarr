"""Play a title from Plex in the browser, the way Plex Web does it.

Curatarr asks Plex's universal transcoder for an HLS stream and passes the playlists and
segments through its own server, so the Plex token never reaches the browser. Plex decides
per stream whether it can be copied (direct stream) or has to be transcoded, and seeking is
handled by Plex too: asking for a segment far ahead makes Plex restart the transcode there.

Subtitles are not sent to Plex at all. The browser draws Curatarr's own cues over the video,
so edits and offsets show at once and Plex's own subtitle timing cannot get in the way.
"""
import asyncio
import time
import uuid
from pathlib import Path
from urllib.parse import urlencode

import httpx

from . import db, events, library

TRANSCODE = "/video/:/transcode/universal"
SESSION_TTL = 6 * 3600
# The lab reports the position every 5 s. No word for this long means the page is gone.
SILENT_STOP = 45
# Paused this long: the stream to Plex is stopped (the lab starts it again from there on play).
PAUSED_STOP = 5 * 60
CLIENT_ID = "curatarr-player"

# Same product and platform as Plex Web, so Plex picks the profile it uses for browsers.
CLIENT_HEADERS = {
    "X-Plex-Client-Identifier": CLIENT_ID,
    "X-Plex-Product": "Plex Web",
    "X-Plex-Platform": "Chrome",
    "X-Plex-Device": "Curatarr",
    "X-Plex-Device-Name": "Curatarr",
    "X-Plex-Version": "4.145.0",
    "Accept": "application/json",
}

MODES = {
    # Copy the video when the browser can play it; audio always becomes AAC.
    # If Plex has to transcode after all, never at 4K: 1080p is plenty to check subtitles
    # and a quarter of the work.
    "direct": {"directStream": 1, "videoQuality": 100, "videoResolution": "1920x1080", "maxVideoBitrate": 200000},
    "1080p": {"directStream": 0, "videoQuality": 100, "videoResolution": "1920x1080", "maxVideoBitrate": 20000},
    # Default for checking subtitles: enough picture to follow, light for Plex and the browser.
    "720p": {"directStream": 0, "videoQuality": 60, "videoResolution": "1280x720", "maxVideoBitrate": 2000},
}

_sessions: dict[str, dict] = {}
_http: httpx.AsyncClient | None = None


def _client() -> httpx.AsyncClient:
    global _http
    if _http is None:
        _http = httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0), follow_redirects=False)
    return _http


def _expire():
    now = time.time()
    for sid in [s for s, v in _sessions.items() if now - v["used"] > SESSION_TTL]:
        _sessions.pop(sid, None)


def _profile_extra(hevc: bool) -> str:
    """Tell Plex what a browser's Media Source can take: H.264 at 8 bit and a sane level,
    and stereo AAC. 10-bit H.264, very high levels and 6- or 8-channel AAC are the usual
    reasons a browser refuses a transcoded stream (bufferAppendError)."""
    codecs = "h264,hevc" if hevc else "h264"
    return "+".join([
        f"add-transcode-target(type=videoProfile&context=streaming&protocol=hls&container=mpegts"
        f"&videoCodec={codecs}&audioCodec=aac)",
        "add-limitation(scope=videoCodec&scopeName=h264&type=upperBound&name=video.bitDepth&value=8)",
        "add-limitation(scope=videoCodec&scopeName=h264&type=upperBound&name=video.level&value=51)",
        "add-limitation(scope=videoCodec&scopeName=h264&type=match&name=video.profile&list=baseline|main|high)",
        "add-limitation(scope=videoAudioCodec&scopeName=aac&type=upperBound&name=audio.channels&value=2)",
    ])


def _streams(decision: dict) -> dict:
    """Summarise Plex's decision: what happens to video and audio, and why."""
    mc = (decision or {}).get("MediaContainer", {}) or {}
    out = {"general": mc.get("generalDecisionText"), "direct_play": mc.get("directPlayDecisionText"),
           "transcode": mc.get("transcodeDecisionText"), "video": None, "audio": None, "container": None}
    try:
        media = mc["Metadata"][0]["Media"][0]
        out["container"] = media.get("container")
        out["protocol"] = media.get("protocol")
        for st in media["Part"][0].get("Stream", []):
            kind = {1: "video", 2: "audio"}.get(st.get("streamType"))
            if kind and out[kind] is None:
                out[kind] = {"codec": st.get("codec"), "decision": st.get("decision") or "copy",
                             "width": st.get("width"), "height": st.get("height"),
                             "channels": st.get("channels"), "hw": st.get("transcodeHwRequested"),
                             "profile": st.get("profile"), "bit_depth": st.get("bitDepth"),
                             "dovi": bool(st.get("DOVIPresent")), "color_trc": st.get("colorTrc")}
    except (KeyError, IndexError, TypeError):
        pass
    return out


async def start(item_id: int, mode: str = "720p", hevc: bool = False) -> dict:
    _expire()
    item = await db.fetchone("SELECT id, kind, title, plex_key FROM item WHERE id=?", (item_id,))
    if not item or not item.get("plex_key"):
        raise LookupError("This title is not in Plex")
    if item["kind"] == "show":
        raise LookupError("Pick an episode, not the whole series")
    conn = await library.plex_connection()
    if not conn:
        raise LookupError("No Plex server configured")
    sid = uuid.uuid4().hex
    params = {
        "hasMDE": 1, "path": f"/library/metadata/{item['plex_key']}", "mediaIndex": 0, "partIndex": 0,
        "protocol": "hls", "fastSeek": 1, "directPlay": 0, "directStreamAudio": 0, "copyts": 1,
        "subtitles": "none", "audioBoost": 100, "location": "lan", "offset": 0,
        "session": sid, "X-Plex-Session-Identifier": sid,
        "X-Plex-Client-Profile-Extra": _profile_extra(hevc),
        **MODES.get(mode, MODES["720p"]),
    }
    base = conn["url"].rstrip("/")
    headers = {**CLIENT_HEADERS, "X-Plex-Token": conn.get("api_key", "")}
    started = time.monotonic()
    resp = await _client().get(f"{base}{TRANSCODE}/decision", params=params, headers=headers)
    decision_ms = int((time.monotonic() - started) * 1000)
    if resp.status_code >= 400:
        await events.log("plex", f"Player: Plex refused playback of {item['title']} ({resp.status_code})",
                         level="error", item_id=item_id, detail={"body": resp.text[:300]})
        raise RuntimeError(f"Plex answered {resp.status_code}")
    try:
        decision = resp.json()
    except ValueError:
        decision = {}
    _sessions[sid] = {"base": base, "headers": {**headers, "X-Plex-Session-Identifier": sid},
                      "params": params, "item_id": item_id, "plex_key": item["plex_key"], "used": time.time()}
    info = _streams(decision)
    _sessions[sid]["codecs"] = _codecs(info)
    await events.log("plex", f"Player: started {mode} stream of {item['title']} "
                     f"(video {((info['video'] or {}).get('decision') or '?')}, "
                     f"audio {((info['audio'] or {}).get('decision') or '?')})",
                     item_id=item_id, detail={"decision_ms": decision_ms, **info})
    duration = await db.fetchone("SELECT MAX(duration) AS d, MAX(video_codec) AS codec, MAX(dynamic_range) AS dr "
                                 "FROM media_file WHERE item_id=?", (item_id,))
    return {"session": sid, "url": f"/api/player/{sid}/start.m3u8", "decision": info,
            "decision_ms": decision_ms, "duration": (duration or {}).get("d"), "title": item["title"],
            "file": {"codec": (duration or {}).get("codec"), "dynamic_range": (duration or {}).get("dr")}}


def _codecs(info: dict) -> str:
    """The CODECS attribute for the master playlist, from Plex's decision. Plex leaves it out,
    and without it the browser player sets up only the tracks it finds in the first segment;
    Plex's first transcoded segment often has no audio, so audio then has nowhere to go."""
    video = ((info.get("video") or {}).get("codec") or "h264").lower()
    v = "hvc1.2.4.L153.B0" if video in ("hevc", "h265") else "avc1.640028"
    return f"{v},mp4a.40.2"


def _add_codecs(text: str, codecs: str) -> str:
    out = []
    for line in text.splitlines():
        if line.startswith("#EXT-X-STREAM-INF:") and "CODECS=" not in line:
            line = f'{line},CODECS="{codecs}"'
        out.append(line)
    return "\n".join(out) + "\n"


def _rewrite(text: str, sid: str, base: str) -> str:
    """Playlists normally use relative paths. If Plex ever answers with absolute ones,
    point them back through Curatarr and drop any token."""
    prefix = f"{base}{TRANSCODE}/"
    out = []
    for line in text.splitlines():
        if line.startswith(prefix):
            rest = line[len(prefix):]
            path, _, query = rest.partition("?")
            query = "&".join(p for p in query.split("&") if p and not p.lower().startswith("x-plex-token="))
            line = f"/api/player/{sid}/{path}" + (f"?{query}" if query else "")
        out.append(line)
    return "\n".join(out) + "\n"


async def proxy(sid: str, path: str, query: str):
    """Fetch a playlist or segment of a known session from Plex. Returns (status, headers, body-or-stream)."""
    sess = _sessions.get(sid)
    if not sess:
        raise LookupError("Unknown or expired player session")
    if ".." in path or path.startswith("/"):
        raise LookupError("Bad path")
    sess["used"] = time.time()
    if path == "start.m3u8":
        url = f"{sess['base']}{TRANSCODE}/start.m3u8?{urlencode(sess['params'])}"
    else:
        url = f"{sess['base']}{TRANSCODE}/{path}" + (f"?{query}" if query else "")
    req = _client().build_request("GET", url, headers=sess["headers"])
    resp = await _client().send(req, stream=True)
    ctype = resp.headers.get("content-type", "")
    if path.endswith(".m3u8") or "mpegurl" in ctype:
        body = await resp.aread()
        await resp.aclose()
        text = _rewrite(body.decode("utf-8", "replace"), sid, sess["base"])
        if "#EXT-X-STREAM-INF" in text and sess.get("codecs"):
            text = _add_codecs(text, sess["codecs"])
        return resp.status_code, "application/vnd.apple.mpegurl", text.encode()
    return resp.status_code, ctype or "video/mp2t", resp


async def timeline(sid: str, position: float, state: str = "playing", duration: float | None = None):
    """Tell Plex where playback is, like Plex Web does every few seconds. Plex transcodes a
    stretch ahead of this position and then rests; without it Plex assumes playback is still
    at the start, stops transcoding, and the player runs dry."""
    sess = _sessions.get(sid)
    if not sess:
        raise LookupError("Unknown or expired player session")
    sess["used"] = time.time()
    if state not in ("playing", "paused", "buffering", "stopped"):
        state = "playing"
    if state == "paused":
        sess.setdefault("paused_since", time.time())
    else:
        sess.pop("paused_since", None)
    sess["position"] = position
    if state == "stopped":
        await stop(sid, position=position)
        return
    params = {"ratingKey": sess["plex_key"], "key": f"/library/metadata/{sess['plex_key']}",
              "state": state, "time": int(max(0.0, position) * 1000), "playbackTime": int(max(0.0, position) * 1000),
              "hasMDE": 1}
    if duration:
        params["duration"] = int(duration * 1000)
    await _client().get(f"{sess['base']}/:/timeline", params=params, headers=sess["headers"])
    await _client().get(f"{sess['base']}{TRANSCODE}/ping", params={"session": sid}, headers=sess["headers"])


async def status(sid: str) -> dict:
    """How Plex's transcoder is doing for this session: speed and hardware use."""
    sess = _sessions.get(sid)
    if not sess:
        raise LookupError("Unknown or expired player session")
    sess["used"] = time.time()
    resp = await _client().get(f"{sess['base']}/transcode/sessions", headers=sess["headers"])
    if resp.status_code >= 400:
        return {"found": False}
    for ts in (resp.json().get("MediaContainer", {}) or {}).get("TranscodeSession", []) or []:
        if sid in str(ts.get("key", "")):
            return {"found": True, "speed": ts.get("speed"), "throttled": ts.get("throttled"),
                    "progress": ts.get("progress"), "video": ts.get("videoDecision"), "audio": ts.get("audioDecision"),
                    "width": ts.get("width"), "height": ts.get("height"),
                    "source_codec": ts.get("sourceVideoCodec"),
                    "hw_requested": ts.get("transcodeHwRequested"), "hw_decoding": ts.get("transcodeHwDecoding"),
                    "hw_encoding": ts.get("transcodeHwEncoding"), "hw_full": ts.get("transcodeHwFullPipeline")}
    return {"found": False}


async def stop(sid: str, position: float | None = None, reason: str | None = None):
    """End the playback the way Plex Web does: report it stopped (so it leaves Plex's Now Playing)
    and stop the transcoder (so Plex stops working on it)."""
    sess = _sessions.pop(sid, None)
    if not sess:
        return
    pos = position if position is not None else sess.get("position") or 0
    try:
        await _client().get(f"{sess['base']}/:/timeline", headers=sess["headers"], params={
            "ratingKey": sess["plex_key"], "key": f"/library/metadata/{sess['plex_key']}", "state": "stopped",
            "time": int(max(0.0, pos) * 1000), "hasMDE": 1})
    except httpx.HTTPError:
        pass
    try:
        await _client().get(f"{sess['base']}{TRANSCODE}/stop", params={"session": sid}, headers=sess["headers"])
    except httpx.HTTPError:
        pass
    await events.log("plex", "Player: stopped" + (f" – {reason}" if reason else ""), item_id=sess.get("item_id"))


async def _orphans():
    """Plex sessions of Curatarr's player that this run of Curatarr doesn't know (left from before
    a restart): stop their transcoding."""
    conn = await library.plex_connection()
    if not conn:
        return
    base = conn["url"].rstrip("/")
    headers = {**CLIENT_HEADERS, "X-Plex-Token": conn.get("api_key", "")}
    try:
        resp = await _client().get(f"{base}/status/sessions", headers=headers)
        items = (resp.json().get("MediaContainer", {}) or {}).get("Metadata", []) or [] if resp.status_code < 400 else []
    except (httpx.HTTPError, ValueError):
        return
    for m in items:
        if (m.get("Player") or {}).get("machineIdentifier") != CLIENT_ID:
            continue
        key = ((m.get("TranscodeSession") or {}).get("key") or "").rsplit("/", 1)[-1]
        sid = (m.get("Session") or {}).get("id") or key
        if not key or key in _sessions or sid in _sessions:
            continue
        try:
            await _client().get(f"{base}/:/timeline", headers={**headers, "X-Plex-Session-Identifier": key}, params={
                "ratingKey": m.get("ratingKey"), "key": m.get("key"), "state": "stopped", "time": m.get("viewOffset") or 0, "hasMDE": 1})
            await _client().get(f"{base}{TRANSCODE}/stop", params={"session": key}, headers=headers)
            await events.log("plex", f"Player: stopped a leftover stream of {m.get('title')}", level="warning")
        except httpx.HTTPError:
            pass


_watch: asyncio.Task | None = None


async def watchdog():
    """Stops playbacks whose page is gone or that have been paused a long time."""
    await asyncio.sleep(20)
    await _orphans()
    while True:
        await asyncio.sleep(10)
        now = time.time()
        for sid, sess in list(_sessions.items()):
            if now - sess["used"] > SILENT_STOP:
                await stop(sid, reason="the page was closed")
            elif sess.get("paused_since") and now - sess["paused_since"] > PAUSED_STOP:
                await stop(sid, reason=f"paused for {PAUSED_STOP // 60} minutes")


def start_watchdog():
    global _watch
    if _watch is None or _watch.done():
        _watch = asyncio.create_task(watchdog())
    return _watch


# ---------------------------------------------------------------- subtitles for the overlay

async def subtitle_sources(item_id: int) -> list[dict]:
    """Text subtitles that can be drawn over the video: external files next to it, and embedded
    tracks Curatarr has copied out."""
    rows = await db.fetchall("SELECT media_file_id, kind, ref, format, language, forced, sdh, score, cache_path FROM subtitle "
                             "WHERE item_id=? ORDER BY kind DESC, language, ref", (item_id,))
    out = []
    for r in rows:
        if r["kind"] == "external" and (r["format"] or "") in ("srt", "ass", "ssa", "vtt"):
            out.append({"id": f"{r['media_file_id']}:{r['ref']}", "file": r["ref"], "language": r["language"],
                        "forced": bool(r["forced"]), "sdh": bool(r["sdh"]), "score": r["score"], "kind": "external"})
        elif r["kind"] == "embedded" and r["cache_path"]:
            label = f"Embedded {(r['language'] or '??').upper()}{' forced' if r['forced'] else ''}{' SDH' if r['sdh'] else ''} (track {int(r['ref']) + 1})"
            out.append({"id": f"{r['media_file_id']}:emb:{r['ref']}", "file": label, "language": r["language"],
                        "forced": bool(r["forced"]), "sdh": bool(r["sdh"]), "score": r["score"], "kind": "embedded"})
    for f in await db.fetchall("SELECT f.id, f.kind, s.media_file_id, COALESCE(f.language, s.language) AS language FROM subfix f "
                               "JOIN subtitle s ON s.id=f.subtitle_id WHERE f.item_id=? AND f.status='pending' ORDER BY f.id DESC", (item_id,)):
        what = "Translation" if f["kind"] == "translation" else "Proposal"
        out.insert(0, {"id": f"{f['media_file_id']}:prop:{f['id']}", "file": f"{what} {(f['language'] or '').upper()} (not saved yet)",
                       "language": f["language"], "forced": False, "sdh": False, "score": None, "kind": "proposal"})
    return out


async def subtitle_cues(item_id: int, source: str) -> list[dict]:
    import pysubs2

    from .paths import map_path

    file_id, _, name = source.partition(":")
    if name.startswith("prop:"):
        fix = await db.fetchone("SELECT path FROM subfix WHERE id=? AND item_id=?", (int(name[5:]), item_id))
        if not fix or not fix["path"] or not Path(fix["path"]).exists():
            raise LookupError("This proposal is gone")
        path = Path(fix["path"])
    elif name.startswith("emb:"):
        sub = await db.fetchone("SELECT cache_path FROM subtitle WHERE media_file_id=? AND item_id=? AND kind='embedded' AND ref=?",
                                (int(file_id), item_id, name[4:]))
        if not sub or not sub["cache_path"] or not Path(sub["cache_path"]).exists():
            raise LookupError("This embedded subtitle has not been read yet")
        path = Path(sub["cache_path"])
    else:
        known = await db.fetchone("SELECT 1 FROM subtitle WHERE media_file_id=? AND item_id=? AND kind='external' AND ref=?",
                                  (int(file_id), item_id, name))
        row = await db.fetchone("SELECT local_path, plex_path FROM media_file WHERE id=? AND item_id=?", (int(file_id), item_id))
        if not known or not row:
            raise LookupError("Subtitle not found")
        local = row.get("local_path") or map_path(row["plex_path"], await db.get_setting("path_mappings"))
        if not local:
            raise LookupError("The video is not reachable inside the container")
        path = Path(local).parent / name
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", "replace")
    subs = pysubs2.SSAFile.from_string(text)
    cues = []
    for ev in subs:
        if ev.is_comment:
            continue
        text = ev.plaintext.strip()
        if text:
            cues.append({"s": ev.start / 1000, "e": ev.end / 1000, "t": text})
    cues.sort(key=lambda c: c["s"])
    return cues
