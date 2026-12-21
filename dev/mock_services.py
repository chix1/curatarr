"""Fake Plex, Radarr and Sonarr for local development without a real server.

    python dev/make_media.py /tmp/curatarr-media
    python dev/mock_services.py /tmp/curatarr-media      # serves on :32400 (Plex) and :7878 (Arr)

Point Curatarr at http://localhost:32400 (token: dev) and http://localhost:7878 (key: dev) for both
Radarr and Sonarr.
"""
import io
import os
import sys

import uvicorn  # dev only
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response

MEDIA = sys.argv[1] if len(sys.argv) > 1 else "/tmp/curatarr-media"
PLEX_ROOT = "/data/media"   # what Plex "sees"; map it to MEDIA in Curatarr settings

MOVIES = [
    {"ratingKey": "101", "title": "Arrival", "year": 2016, "tmdb": "329865", "imdb": "tt2543164",
     "file": "movies/Arrival (2016)/Arrival (2016).mkv", "color": "0x34495e"},
    {"ratingKey": "102", "title": "Blade Runner 2049", "year": 2017, "tmdb": "335984", "imdb": "tt1856101",
     "file": "movies/Blade Runner 2049 (2017)/Blade Runner 2049 (2017).mkv", "color": "0xd35400"},
    {"ratingKey": "103", "title": "Dune", "year": 2021, "tmdb": "438631", "imdb": "tt1160419",
     "file": "movies/Dune (2021)/Dune (2021).mkv", "color": "0xc29a5b"},
    {"ratingKey": "104", "title": "Home Video", "year": None, "tmdb": None, "imdb": None, "local": True,
     "file": "movies/Home Video/Home Video.mkv", "color": "0x7f8c8d"},
]
# A second movie library the user can leave out of curation.
FOREIGN = [{"ratingKey": "301", "title": "Foreign Film", "year": 2019, "tmdb": "555001", "imdb": None,
            "file": "movies-foreign/Foreign Film (2019)/Foreign Film (2019).mkv", "color": "0x16a085"}]

SHOWS = [{"ratingKey": "201", "title": "Severance", "year": 2022, "tvdb": "371980", "color": "0x2c3e50",
          "episodes": [(1, 1, "Good News About Hell"), (1, 2, "Half Loop"), (2, 1, "Hello, Ms. Cobel")]}]

FINDS: dict | None = None          # with GOAL_CASES: what Bazarr can find per film (see goal_cases.py)
if os.environ.get("GOAL_CASES"):
    import json
    from goal_cases import MOVIES as _GOAL
    MOVIES, FOREIGN, SHOWS = _GOAL, [], []
    with open(os.path.join(MEDIA, "bazarr-finds.json")) as _f:
        FINDS = json.load(_f)


def _current(m):
    """A film repacked as MKV has a new name; like the real ones, the mocks see what is on disk."""
    mkv = os.path.splitext(m["file"])[0] + ".mkv"
    if not os.path.exists(os.path.join(MEDIA, m["file"])) and os.path.exists(os.path.join(MEDIA, mkv)):
        m["file"] = mkv


plex = FastAPI()
EDITS: dict[str, dict] = {}     # ratingKey -> edited fields, locks and genres, like Plex would store them
arr = FastAPI()


def guids(m):
    out = []
    for k in ("imdb", "tmdb", "tvdb"):
        if m.get(k):
            out.append({"id": f"{k}://{m[k]}"})
    return out


def movie_row(m):
    _current(m)
    row = _movie_row(m)
    e = EDITS.get(m["ratingKey"], {})
    row.update(e.get("values", {}))
    if "genres" in e:
        row["Genre"] = [{"tag": g} for g in e["genres"]]
    if "match" in e:
        row.update(e["match"])
    row["Field"] = [{"name": n, "locked": True} for n in e.get("locks", [])]
    if m["ratingKey"] == "101":
        row["userRating"] = 10.0          # five stars from the owner
    return row


STREAMS = {
    "101": [  # HDR10 HEVC, TrueHD Atmos + Swedish AC3, embedded English and external Swedish subs
        {"streamType": 1, "codec": "hevc", "profile": "main 10", "bitDepth": 10, "width": 3840, "height": 2160,
         "colorPrimaries": "bt2020", "colorTrc": "smpte2084", "colorSpace": "bt2020nc", "colorRange": "tv",
         "bitrate": 52000, "frameRate": "23.976", "displayTitle": "4K HDR10 (HEVC Main 10)", "title": "Arrival.2016.2160p.UHD.BluRay.x265-GRP"},
        {"streamType": 2, "index": 1, "codec": "truehd", "channels": 8, "audioChannelLayout": "7.1", "languageCode": "eng",
         "default": True, "displayTitle": "English (TRUEHD 7.1)", "extendedDisplayTitle": "English (Dolby TrueHD Atmos 7.1)"},
        {"streamType": 2, "index": 2, "codec": "ac3", "channels": 6, "audioChannelLayout": "5.1(side)", "languageCode": "swe",
         "title": "Swedish"},
        {"streamType": 3, "index": 3, "codec": "srt", "languageCode": "eng", "title": "English"},
        {"streamType": 3, "codec": "srt", "languageCode": "swe", "key": "/library/streams/9001", "title": "Arrival (2016).sv.srt"},
    ],
    "102": [  # Dolby Vision profile 8.1 in AV1? keep it realistic: HEVC DV P8
        {"streamType": 1, "codec": "hevc", "bitDepth": 10, "width": 3840, "height": 1600, "colorTrc": "smpte2084",
         "colorPrimaries": "bt2020", "DOVIPresent": True, "DOVIProfile": 8, "DOVIBLCompatID": 1,
         "displayTitle": "4K DoVi/HDR10 (HEVC Main 10)"},
        {"streamType": 2, "index": 1, "codec": "eac3", "channels": 6, "languageCode": "eng", "default": True,
         "extendedDisplayTitle": "English (DDP 5.1 Atmos)"},
        {"streamType": 2, "index": 2, "codec": "dca", "profile": "ma", "channels": 8, "languageCode": "und"},
    ],
    "103": [  # SDR without colour info
        {"streamType": 1, "codec": "h264", "bitDepth": 8, "width": 1920, "height": 1080, "displayTitle": "1080p (H.264)"},
        {"streamType": 2, "index": 1, "codec": "aac", "channels": 2, "languageCode": "eng", "default": True},
        {"streamType": 3, "index": 2, "codec": "pgs", "languageCode": "swe", "forced": True},
    ],
}


def _movie_row(m):
    row = _movie_row_base(m)
    part = row["Media"][0]["Part"][0]
    if m["ratingKey"] in STREAMS:
        part["Stream"] = STREAMS[m["ratingKey"]]
        part["size"] = 4_000_000_000
        row["Media"][0]["container"] = "mkv"
        row["Media"][0]["duration"] = 6960000
    return row


def _movie_row_base(m):
    return {"ratingKey": m["ratingKey"], "type": "movie", "title": m["title"], "year": m["year"],
            "summary": f"Mock summary for {m['title']}.", "thumb": f"/library/metadata/{m['ratingKey']}/thumb/1",
            "art": f"/library/metadata/{m['ratingKey']}/art/1", "librarySectionID": 1,
            "guid": "local://104" if m.get("local") else f"plex://movie/{m['ratingKey']}", "Guid": guids(m),
            "Genre": [{"tag": "Science Fiction"}], "contentRating": "PG-13", "studio": "Mock Studio",
            "rating": 8.1, "audienceRating": 8.4, "ratingImage": "rottentomatoes://image.rating.ripe",
            "audienceRatingImage": "rottentomatoes://image.rating.upright", "addedAt": 1700000000 + int(m["ratingKey"]),
            "Media": [{"Part": [{"file": f"{PLEX_ROOT}/{m['file']}"}]}]}


def show_row(s):
    return {"ratingKey": s["ratingKey"], "type": "show", "title": s["title"], "year": s["year"],
            "summary": "Mock show.", "thumb": f"/library/metadata/{s['ratingKey']}/thumb/1",
            "art": f"/library/metadata/{s['ratingKey']}/art/1", "guid": f"plex://show/{s['ratingKey']}",
            "Guid": guids(s), "librarySectionID": 2, "addedAt": 1700000500}


def episode_rows(s):
    for season, ep, title in s["episodes"]:
        key = f"{s['ratingKey']}{season}{ep:02d}"
        path = f"{PLEX_ROOT}/tv/{s['title']}/Season {season:02d}/{s['title']} - S{season:02d}E{ep:02d}.mkv"
        yield {"ratingKey": key, "type": "episode", "title": title, "parentIndex": season, "index": ep,
               "grandparentRatingKey": s["ratingKey"], "grandparentTitle": s["title"], "librarySectionID": 2,
               "thumb": f"/library/metadata/{key}/thumb/1", "guid": f"plex://episode/{key}",
               "Media": [{"Part": [{"file": path}]}]}


@plex.get("/library/sections")
def sections():
    return {"MediaContainer": {"Directory": [
        {"key": "1", "type": "movie", "title": "Movies", "Location": [{"path": f"{PLEX_ROOT}/movies"}]},
        {"key": "2", "type": "show", "title": "TV Shows", "Location": [{"path": f"{PLEX_ROOT}/tv"}]},
        {"key": "3", "type": "movie", "title": "Foreign", "Location": [{"path": f"{PLEX_ROOT}/movies-foreign"}]}]}}


@plex.get("/library/sections/{key}/all")
def section_all(key: str, request: Request):
    t = request.query_params.get("type")
    if key == "1":
        rows = [movie_row(m) for m in MOVIES]
    elif key == "3":
        rows = [{**movie_row(m), "librarySectionID": 3} for m in FOREIGN]
    elif t == "4":
        rows = [e for s in SHOWS for e in episode_rows(s)]
    else:
        rows = [show_row(s) for s in SHOWS]
    return {"MediaContainer": {"size": len(rows), "totalSize": len(rows), "Metadata": rows}}


@plex.get("/library/metadata/{key}")
def metadata(key: str):
    if "," in key:
        rows = []
        for k in key.split(","):
            rows += metadata(k)["MediaContainer"]["Metadata"]
        return {"MediaContainer": {"Metadata": rows}}
    for m in MOVIES + FOREIGN:
        if m["ratingKey"] == key:
            return {"MediaContainer": {"Metadata": [movie_row(m)]}}
    for s in SHOWS:
        if s["ratingKey"] == key:
            return {"MediaContainer": {"Metadata": [show_row(s)]}}
        for e in episode_rows(s):
            if e["ratingKey"] == key:
                return {"MediaContainer": {"Metadata": [e]}}
    return {"MediaContainer": {"Metadata": []}}


@plex.get("/photo/:/transcode")
def photo(url: str, width: int = 300, height: int = 450):
    from PIL import Image, ImageDraw
    key = url.split("/")[3]
    color = next((m["color"] for m in MOVIES + SHOWS if key.startswith(m["ratingKey"])), "0x555555")
    title = next((m["title"] for m in MOVIES + SHOWS if key.startswith(m["ratingKey"])), "?")
    img = Image.new("RGB", (width, height), "#" + color[2:])
    d = ImageDraw.Draw(img)
    d.rectangle([0, height * 0.7, width, height], fill="#00000088")
    d.text((12, height * 0.75), title, fill="white", font_size=max(14, width // 12))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return Response(buf.getvalue(), media_type="image/jpeg")


# ---- Universal transcoder, enough of it to test the player. One pre-made 5 minute HLS stream with a
# running timestamp in the picture is served for every title; jumping far ahead costs a short delay,
# like Plex restarting its transcoder.
HLS_DIR = "/tmp/curatarr-mock-hls"
HLS_LAST: dict[str, int] = {}
HLS_KIND: dict[str, str] = {}
# Titles that show the two ways direct stream can fail in a browser (by rating key):
# Plex announces an HEVC copy, or Plex says H.264 but the stream is HEVC.
HEVC_ANNOUNCED, HEVC_UNANNOUNCED = "102", "103"
# A title whose first segment has no audio, like Plex's transcoder can produce.
AUDIO_LATE = "104"


def _hls(kind: str = "h264"):
    import os
    import subprocess
    d = {"h264": HLS_DIR, "hevc": f"{HLS_DIR}-hevc", "late": f"{HLS_DIR}-late"}[kind]
    if not os.path.exists(f"{d}/index.m3u8"):
        os.makedirs(d, exist_ok=True)
        codec = (["-c:v", "libx265", "-preset", "ultrafast", "-tag:v", "hvc1"] if kind == "hevc"
                 else ["-c:v", "libx264", "-preset", "ultrafast"])
        late = ["-itsoffset", "4.5"] if kind == "late" else []
        subprocess.run(["ffmpeg", "-y", "-v", "error",
                        "-f", "lavfi", "-i", "testsrc=size=640x360:rate=24:duration=300:decimals=1",
                        *late, "-f", "lavfi", "-i", "sine=frequency=330:duration=300",
                        *codec, "-g", "48", "-keyint_min", "48",
                        "-c:a", "aac", "-b:a", "96k", "-f", "hls", "-hls_time", "4", "-hls_playlist_type", "vod",
                        "-hls_segment_filename", f"{d}/%05d.ts", f"{d}/index.m3u8"], check=True)
    return d


@plex.get("/video/:/transcode/universal/decision")
def tc_decision(path: str, directStream: int = 1, request: Request = None):
    copy = "copy" if directStream else "transcode"
    codec = "hevc" if directStream and path.endswith("/" + HEVC_ANNOUNCED) else "h264"
    return {"MediaContainer": {"generalDecisionText": "Direct Stream" if directStream else "Transcode",
            "Metadata": [{"Media": [{"container": "mpegts", "protocol": "hls", "Part": [{"Stream": [
                {"streamType": 1, "codec": codec, "decision": copy, "width": 640, "height": 360},
                {"streamType": 2, "codec": "aac", "decision": "transcode", "channels": 2}]}]}]}]}}


@plex.get("/video/:/transcode/universal/start.m3u8")
def tc_start(session: str, path: str = "", directStream: int = 1):
    key = path.rsplit("/", 1)[-1]
    HLS_KIND[session] = ("hevc" if directStream and key in (HEVC_ANNOUNCED, HEVC_UNANNOUNCED)
                         else "late" if key == AUDIO_LATE else "h264")
    _hls(HLS_KIND[session])
    return Response(f"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=640x360\nsession/{session}/base/index.m3u8\n",
                    media_type="application/vnd.apple.mpegurl")


@plex.get("/video/:/transcode/universal/session/{sid}/base/{name}")
def tc_segment(sid: str, name: str):
    import time
    d = _hls(HLS_KIND.get(sid, "h264"))
    data = open(f"{d}/{name}", "rb").read()
    if name.endswith(".m3u8"):
        return Response(data, media_type="application/vnd.apple.mpegurl")
    n = int(name.split(".")[0])
    if abs(n - HLS_LAST.get(sid, -1) - 1) > 2:
        time.sleep(0.6)     # a seek outside what is transcoded: Plex restarts there
    HLS_LAST[sid] = n
    return Response(data, media_type="video/mp2t")


TIMELINE: dict[str, dict] = {}


@plex.get("/:/timeline")
def timeline(request: Request, state: str = "", time: int = 0):
    TIMELINE[request.headers.get("X-Plex-Session-Identifier", "")] = {"state": state, "time": time}
    return Response(status_code=200)


@plex.get("/transcode/sessions")
def tc_sessions():
    return {"MediaContainer": {"TranscodeSession": [
        {"key": f"/transcode/sessions/{sid}", "speed": 2.4, "throttled": False, "progress": 12.5,
         "videoDecision": "transcode", "audioDecision": "transcode", "width": 1920, "height": 1080,
         "sourceVideoCodec": "hevc", "transcodeHwRequested": True, "transcodeHwDecoding": "vaapi",
         "transcodeHwEncoding": "vaapi", "transcodeHwFullPipeline": True} for sid in HLS_KIND]}}


STOPPED: list[str] = []
# A playback left over from before a restart of Curatarr (its own player's client id).
LEFTOVER = {"on": True}


@plex.get("/video/:/transcode/universal/ping")
def tc_ping(session: str = ""):
    return Response(status_code=200)


@plex.get("/video/:/transcode/universal/stop")
def tc_stop(session: str = ""):
    STOPPED.append(session)
    if session == "leftover-1":
        LEFTOVER["on"] = False
    return Response(status_code=200)


# Watch history of every account on the server: (ratingKey, grandparentRatingKey, accountID, viewedAt).
HISTORY = [("101", None, 1, 1765000000), ("101", None, 2, 1765100000), ("101", None, 1, 1766000000),
           ("2011" + "01", "201", 3, 1764000000), ("102", None, 2, 1600000000)]


@plex.get("/status/sessions/history/all")
def history_all(request: Request):
    q = request.query_params
    since = int(q.get("viewedAt>", 0) or 0)
    rows = [{"historyKey": f"/status/sessions/history/{i}", "ratingKey": k, "key": f"/library/metadata/{k}",
             "type": "episode" if g else "movie", "viewedAt": t, "accountID": a,
             **({"grandparentRatingKey": g, "grandparentKey": f"/library/metadata/{g}"} if g else {})}
            for i, (k, g, a, t) in enumerate(HISTORY) if t > since]
    rows.sort(key=lambda r: -r["viewedAt"])
    start, size = int(q.get("X-Plex-Container-Start", 0)), int(q.get("X-Plex-Container-Size", 100))
    return {"MediaContainer": {"size": len(rows[start:start + size]), "totalSize": len(rows), "Metadata": rows[start:start + size]}}


@plex.get("/status/sessions")
def status_sessions():
    items = []
    if LEFTOVER["on"]:
        items.append({"ratingKey": "101", "key": "/library/metadata/101", "title": "Arrival", "viewOffset": 60000,
                      "Player": {"machineIdentifier": "curatarr-player", "product": "Plex Web"},
                      "Session": {"id": "leftover-1"}, "TranscodeSession": {"key": "/transcode/sessions/leftover-1"}})
    return {"MediaContainer": {"size": len(items), "Metadata": items}}


COLLECTIONS: dict[str, dict] = {}


@plex.post("/library/collections")
def plex_create_collection(title: str, sectionId: str, type: int = 1):
    cid = str(9000 + len(COLLECTIONS))
    COLLECTIONS[cid] = {"title": title, "section": sectionId, "items": [], "home": False}
    return {"MediaContainer": {"Metadata": [{"ratingKey": cid, "title": title}]}}


@plex.get("/library/collections/{cid}")
def plex_collection(cid: str):
    if cid not in COLLECTIONS:
        return Response(status_code=404)
    return {"MediaContainer": {"Metadata": [{"ratingKey": cid, "title": COLLECTIONS[cid]["title"]}]}}


@plex.get("/library/collections/{cid}/children")
def plex_collection_children(cid: str):
    return {"MediaContainer": {"Metadata": [{"ratingKey": k} for k in COLLECTIONS.get(cid, {}).get("items", [])]}}


@plex.put("/library/collections/{cid}/items")
def plex_collection_add(cid: str, uri: str):
    keys = uri.rsplit("/", 1)[-1].split(",")
    COLLECTIONS[cid]["items"] += [k for k in keys if k not in COLLECTIONS[cid]["items"]]
    return {"MediaContainer": {}}


@plex.delete("/library/collections/{cid}/items/{key}")
def plex_collection_remove(cid: str, key: str):
    COLLECTIONS[cid]["items"] = [k for k in COLLECTIONS[cid]["items"] if k != key]
    return Response(status_code=200)


@plex.delete("/library/collections/{cid}")
def plex_collection_delete(cid: str):
    COLLECTIONS.pop(cid, None)
    return Response(status_code=200)


@plex.post("/hubs/sections/{section}/manage")
def plex_hub_manage(section: str, metadataItemId: str, promotedToOwnHome: int = 0):
    COLLECTIONS[metadataItemId]["home"] = bool(promotedToOwnHome)
    return {"MediaContainer": {"Hub": [{}]}}


@plex.get("/library/sections/{section}/refresh")
def plex_section_refresh(section: str, path: str = ""):
    COLLECTIONS.setdefault("_scans", {"items": []})["items"].append(path)
    return Response(status_code=200)


@plex.get("/_test/collections")
def plex_test_collections():
    return COLLECTIONS


@plex.get("/_test/player")
def test_player():
    return {"timeline": TIMELINE, "stopped": STOPPED, "leftover": LEFTOVER["on"]}


@plex.get("/identity")
def identity_full():
    return {"MediaContainer": {"version": "1.41.0-mock", "machineIdentifier": "mock-machine"}}


@plex.put("/library/metadata/{key}")
def edit(key: str, request: Request):
    e = EDITS.setdefault(key, {"values": {}, "locks": set()})
    q = request.query_params
    genres = [v for k, v in q.multi_items() if k.startswith("genre[") and k.endswith("].tag.tag")]
    if genres:
        e["genres"] = genres
    removed = q.get("genre[].tag.tag-")
    if removed and "genres" in e:
        e["genres"] = [g for g in e["genres"] if g not in removed.split(",")]
    for k, v in q.items():
        if k.endswith(".value"):
            name = k[:-6]
            e["values"][name] = int(v) if name == "year" and v.isdigit() else v
        elif k.endswith(".locked"):
            (e["locks"].add if v == "1" else e["locks"].discard)(k[:-7])
    return Response(status_code=200)


@plex.get("/library/metadata/{key}/matches")
def matches(key: str, title: str = "", year: str = ""):
    by_id = {"tmdb-438631": "2021", "imdb-tt1160419": "2021", "tmdb-841": "1984", "imdb-tt0087182": "1984",
             "tmdb-111": "1984"}   # tmdb-111: a sure hit that turns out to carry another id (for the put-back test)
    if title in by_id:   # Plex's "tmdb-…" / "imdb-…" search: one sure result
        y = by_id[title]
        return {"MediaContainer": {"SearchResult": [{"guid": f"plex://movie/dune-{y}", "name": "Dune", "year": int(y), "score": 100}]}}
    if title.startswith(("tmdb-", "imdb-", "tvdb-")):
        return {"MediaContainer": {"SearchResult": []}}
    return {"MediaContainer": {"SearchResult": [
        {"guid": "plex://movie/dune-1984", "name": "Dune", "year": 1984, "score": 100, "summary": "Lynch's Dune."},
        {"guid": "plex://movie/dune-2021", "name": "Dune", "year": 2021, "score": 92, "summary": "Villeneuve's Dune."},
    ]}}


@plex.put("/library/metadata/{key}/match")
def match(key: str, guid: str, name: str, year: int | None = None):
    ids = {"plex://movie/dune-1984": [{"id": "tmdb://841"}, {"id": "imdb://tt0087182"}],
           "plex://movie/dune-2021": [{"id": "tmdb://438631"}, {"id": "imdb://tt1160419"}]}.get(guid, [])
    EDITS.setdefault(key, {"values": {}, "locks": set()})["match"] = {"guid": guid, "title": name, "year": year, "Guid": ids}
    return Response(status_code=200)


@plex.put("/library/metadata/{key}/analyze")
def analyze(key: str):
    return Response(status_code=200)


@plex.put("/library/metadata/{key}/refresh")
def refresh(key: str):
    return Response(status_code=200)


@arr.get("/api/v3/system/status")
def arr_status():
    return {"version": "5.14.0-mock"}


# What clean-up rules filter on (Radarr's ratings, dates, tags …), and what the rules did.
RMETA = {
    "Arrival": {"ratings": {"imdb": {"value": 7.9, "votes": 750000}, "tmdb": {"value": 7.6, "votes": 18000},
                            "rottenTomatoes": {"value": 94, "votes": 0}}, "genres": ["Drama", "Science Fiction"],
                "inCinemas": "2016-11-11T00:00:00Z", "added": "2023-01-05T10:00:00Z", "tags": [1], "originalLanguage": {"name": "English"},
                "certification": "PG-13", "runtime": 116, "popularity": 41.2},
    "Blade Runner 2049": {"ratings": {"imdb": {"value": 8.0, "votes": 650000}}, "genres": ["Science Fiction"],
                          "inCinemas": "2017-10-06T00:00:00Z", "added": "2024-02-01T10:00:00Z", "originalLanguage": {"name": "English"}},
    "Foreign Film": {"ratings": {"imdb": {"value": 4.2, "votes": 312}, "tmdb": {"value": 5.1, "votes": 40}}, "genres": ["Drama"],
                     "inCinemas": "1958-04-02T00:00:00Z", "added": "2021-06-01T10:00:00Z", "originalLanguage": {"name": "French"}},
}
ARR_DONE: list[dict] = []
DELETED_MOVIES: set[int] = set()


@arr.get("/api/v3/tag")
def arr_tags():
    return [{"id": 1, "label": "keep"}]


@arr.delete("/api/v3/movie/{movie_id}")
def radarr_delete(movie_id: int, deleteFiles: bool = False, addImportExclusion: bool = False):
    DELETED_MOVIES.add(movie_id)
    ARR_DONE.append({"what": "delete movie", "id": movie_id, "deleteFiles": deleteFiles, "exclusion": addImportExclusion})
    return Response(status_code=200)


@arr.post("/api/v3/exclusions")
async def radarr_exclusion(request: Request):
    ARR_DONE.append({"what": "exclusion", **(await request.json())})
    return {"id": len(ARR_DONE)}


@arr.delete("/api/v3/moviefile/bulk")
async def radarr_moviefile_bulk(request: Request):
    ARR_DONE.append({"what": "delete movie files", **(await request.json())})
    return {}


@arr.delete("/api/v3/series/{series_id}")
def sonarr_delete(series_id: int, deleteFiles: bool = False, addImportListExclusion: bool = False):
    ARR_DONE.append({"what": "delete series", "id": series_id, "deleteFiles": deleteFiles, "exclusion": addImportListExclusion})
    return Response(status_code=200)


@arr.get("/_test/arr")
def arr_done():
    return ARR_DONE


@arr.get("/api/v3/movie")
def radarr_movies():
    out = []
    for i, m in enumerate(MOVIES):
        _current(m)
        if not m.get("tmdb"):
            continue
        if m["title"] == "Dune":
            # Wrong match: Radarr owns the Dune (2021) file as the 1984 film.
            out.append({"id": 50, "title": "Dune", "year": 1984, "tmdbId": 841, "titleSlug": "dune-1984",
                        "monitored": True, "path": f"/movies/{m['file'].rsplit('/', 1)[0]}", "hasFile": True,
                        "movieFile": {"path": f"/movies/{m['file']}", "quality": {"quality": {"name": "Bluray-2160p"}}}})
            continue
        if i + 1 in DELETED_MOVIES:
            continue
        out.append({**RMETA.get(m["title"], {}), "id": i + 1, "title": m["title"], "year": m["year"], "tmdbId": int(m["tmdb"]), "imdbId": m["imdb"],
                    "monitored": MONITORED.get(("m", i + 1), i != 1), "qualityProfileId": 1, "titleSlug": m["title"].lower().replace(" ", "-"),
                    "path": f"/movies/{m['title']}", "hasFile": True,
                    "movieFile": {"id": 100 + i, "path": f"/movies/{m['file']}", "size": 4_000_000_000, "releaseGroup": "GRP",
                                  "sceneName": f"{m['title']}.2160p.UHD.BluRay.x265-GRP", "dateAdded": "2025-03-01T12:00:00Z",
                                  "customFormatScore": [1750, 0, 2300][i % 3],
                                  "customFormats": [[{"id": 1, "name": "HDR10"}, {"id": 2, "name": "x265 (HD)"}], [], [{"id": 3, "name": "DV HDR10"}, {"id": 4, "name": "TrueHD Atmos"}]][i % 3],
                                  "mediaInfo": {"videoCodec": "x265", "videoDynamicRangeType": "HDR10", "audioCodec": "TrueHD Atmos", "audioChannels": 7.1, "resolution": "3840x2160"},
                                  "quality": {"quality": {"id": 19 if i == 2 else 7, "name": "Bluray-2160p" if i == 2 else "Bluray-1080p"}, "revision": {"version": 1}}}})
    out.append({"id": 98, "title": "Wanted Only", "tmdbId": 2, "monitored": True, "hasFile": False})
    out.append({"id": 99, "title": "Downloaded Elsewhere", "year": 2020, "tmdbId": 3, "titleSlug": "downloaded-elsewhere",
                "monitored": True, "hasFile": True, "path": "/movies/movies/Downloaded Elsewhere (2020)",
                "movieFile": {"path": "/movies/movies/Downloaded Elsewhere (2020)/Downloaded Elsewhere (2020).mkv"}})
    for m in FOREIGN:   # managed by Radarr, lives in the excluded library
        if 300 in DELETED_MOVIES:
            continue
        out.append({**RMETA.get(m["title"], {}), "id": 300, "title": m["title"], "year": m["year"], "tmdbId": int(m["tmdb"]), "monitored": True,
                    "hasFile": True, "path": f"/movies/{m['file'].rsplit('/', 1)[0]}", "movieFile": {"path": f"/movies/{m['file']}"}})
    return out


@arr.get("/api/v3/rootfolder")
def rootfolders(request: Request):
    return [{"path": "/movies/movies", "unmappedFolders": [{"name": "Loose Folder (2010)",
                                                             "path": "/movies/movies/Loose Folder (2010)"}]}]


MONITORED: dict = {}   # changes made through the editor / monitor endpoints


@arr.put("/api/v3/movie/editor")
async def radarr_editor(request: Request):
    body = await request.json()
    for mid in body.get("movieIds", []):
        if "monitored" in body and body["monitored"] is not None:
            MONITORED[("m", mid)] = bool(body["monitored"])
    return [m for m in radarr_movies() if m["id"] in body.get("movieIds", [])]


@arr.put("/api/v3/episode/monitor")
async def sonarr_episode_monitor(request: Request):
    body = await request.json()
    for eid in body.get("episodeIds", []):
        MONITORED[("e", eid)] = bool(body["monitored"])
    return Response(status_code=202)


@arr.get("/api/v3/episode/{episode_id}")
def sonarr_episode(episode_id: int):
    return {"id": episode_id, "monitored": MONITORED.get(("e", episode_id), True), "hasFile": True}


@arr.get("/api/v3/movie/{movie_id}")
def radarr_movie(movie_id: int):
    m = next((m for m in radarr_movies() if m["id"] == movie_id), None)
    if m:
        m = {**m, "overview": f"Radarr's overview of {m['title']}.", "genres": ["Science Fiction", "Adventure"],
             "certification": "PG-13", "studio": "Radarr Studio", "originalTitle": m["title"]}
    return m


PROFILE = {"id": 1, "name": "UHD Remux", "upgradeAllowed": True, "cutoff": 31, "cutoffFormatScore": 2000, "minFormatScore": 0,
           "items": [{"quality": {"id": 7, "name": "Bluray-1080p"}, "allowed": True}, {"quality": {"id": 19, "name": "Bluray-2160p"}, "allowed": True},
                     {"quality": {"id": 31, "name": "Remux-2160p"}, "allowed": True}],
           "formatItems": [{"format": 1, "name": "HDR10", "score": 500}, {"format": 2, "name": "x265 (HD)", "score": -10000},
                           {"format": 3, "name": "DV HDR10", "score": 1500}, {"format": 4, "name": "TrueHD Atmos", "score": 800},
                           {"format": 5, "name": "Remux Tier 01", "score": 1700}]}


@arr.get("/api/v3/qualityprofile")
def profiles():
    return [PROFILE]


COMMANDS: list = []


@arr.post("/api/v3/command")
async def arr_command(request: Request):
    body = await request.json()
    COMMANDS.append(body)
    return {"id": len(COMMANDS), "name": body.get("name"), "status": "queued"}


@arr.get("/api/v3/release")
def releases(movieId: int | None = None, seriesId: int | None = None, seasonNumber: int | None = None, episodeId: int | None = None):
    base = [
        {"guid": "r1", "indexerId": 1, "indexer": "TrackerOne", "title": "Movie.2016.2160p.UHD.BluRay.REMUX.DV.HDR10.HEVC.TrueHD.7.1.Atmos-FraMeSToR",
         "protocol": "torrent", "size": 62_000_000_000, "age": 400, "ageHours": 9600, "seeders": 41, "leechers": 2,
         "quality": {"quality": {"id": 31, "name": "Remux-2160p"}, "revision": {"version": 1}}, "customFormatScore": 4000,
         "customFormats": [{"id": 3, "name": "DV HDR10"}, {"id": 4, "name": "TrueHD Atmos"}, {"id": 5, "name": "Remux Tier 01"}],
         "approved": True, "rejected": False, "rejections": [], "downloadAllowed": True, "languages": [{"name": "English"}],
         "releaseGroup": "FraMeSToR", "indexerFlags": ["freeleech"], "infoUrl": "https://example.invalid/r1"},
        {"guid": "r2", "indexerId": 2, "indexer": "UsenetOne", "title": "Movie.2016.1080p.BluRay.x265-LQ",
         "protocol": "usenet", "size": 3_000_000_000, "age": 1200, "ageHours": 28800,
         "quality": {"quality": {"id": 7, "name": "Bluray-1080p"}, "revision": {"version": 1}}, "customFormatScore": -9500,
         "customFormats": [{"id": 1, "name": "HDR10"}, {"id": 2, "name": "x265 (HD)"}],
         "approved": False, "rejected": True, "rejections": ["Custom Formats x265 (HD) have score -9500 below minimum 0",
                                                             "Existing file on disk is of equal or higher preference"],
         "downloadAllowed": True, "languages": [{"name": "English"}], "releaseGroup": "LQ"},
        {"guid": "r3", "indexerId": 1, "indexer": "TrackerOne", "title": "Movie.2016.2160p.WEB-DL.DDP5.1.Atmos.DV.HDR10-NEW",
         "protocol": "torrent", "size": 21_000_000_000, "age": 0, "ageHours": 3, "ageMinutes": 180, "seeders": 5, "leechers": 30,
         "quality": {"quality": {"id": 19, "name": "Bluray-2160p"}, "revision": {"version": 2}}, "customFormatScore": 1500,
         "customFormats": [{"id": 3, "name": "DV HDR10"}], "approved": False, "temporarilyRejected": True, "rejected": True,
         "rejections": ["Waiting for better quality release (delay profile)"], "downloadAllowed": True,
         "languages": [{"name": "English"}, {"name": "Swedish"}], "releaseGroup": "NEW", "fullSeason": seasonNumber is not None},
    ]
    return base


GRABBED = []


@arr.post("/api/v3/release")
async def grab(request: Request):
    GRABBED.append(await request.json())
    return {"ok": True}


@arr.get("/api/v3/queue")
def queue(movieIds: int | None = None, seriesIds: int | None = None):
    recs = [{"title": "Movie.2016.2160p.UHD.BluRay.REMUX.DV.HDR10.HEVC.TrueHD.7.1.Atmos-FraMeSToR", "status": "downloading",
             "trackedDownloadState": "downloading", "size": 62_000_000_000, "sizeleft": 31_000_000_000, "timeleft": "00:12:00",
             "quality": {"quality": {"name": "Remux-2160p"}}, "statusMessages": []}] if GRABBED else []
    return {"records": recs}


@arr.get("/api/v3/history/movie")
def history_movie(movieId: int):
    return [{"date": "2025-03-01T12:00:00Z", "eventType": "grabbed", "sourceTitle": "Movie.2016.2160p.UHD.BluRay.x265-GRP",
             "quality": {"quality": {"name": "Bluray-2160p"}}, "customFormatScore": 1750, "data": {"indexer": "TrackerOne", "downloadClient": "qBittorrent"}},
            {"date": "2025-03-01T13:00:00Z", "eventType": "downloadFolderImported", "sourceTitle": "Movie.2016.2160p.UHD.BluRay.x265-GRP",
             "quality": {"quality": {"name": "Bluray-2160p"}}, "data": {}}]


@arr.get("/api/v3/history/series")
def history_series(seriesId: int):
    return []


@arr.get("/api/v3/series/{series_id}")
def one_series(series_id: int):
    return {**sonarr_series()[0], "qualityProfileId": 1}


DELETED_FILES = []


@arr.delete("/api/v3/moviefile/{file_id}")
def delete_moviefile(file_id: int):
    DELETED_FILES.append(("movie", file_id))
    return {}


@arr.delete("/api/v3/episodefile/{file_id}")
def delete_episodefile(file_id: int):
    DELETED_FILES.append(("episode", file_id))
    return {}


@arr.get("/_test/damaged")
def test_damaged():
    return {"deleted": DELETED_FILES, "grabbed": GRABBED}


@arr.get("/api/v3/episode")
def sonarr_episodes(seriesId: int):
    out = []
    for i, (season, ep, title) in enumerate(SHOWS[0]["episodes"]):
        out.append({"id": 500 + i, "seasonNumber": season, "episodeNumber": ep, "title": title, "episodeFileId": 600 + i, "hasFile": True,
                    "monitored": MONITORED.get(("e", 500 + i), True)})
    return out


@arr.get("/api/v3/episodefile")
def sonarr_episode_files(seriesId: int):
    s = SHOWS[0]
    return [{"id": 600 + i, "seasonNumber": season, "path": f"/tv/{s['title']}/Season {season:02d}/{s['title']} - S{season:02d}E{ep:02d}.mkv",
             "customFormatScore": [1200, 300, 2500][i], "customFormats": [{"id": 1, "name": "HDR10"}],
             "quality": {"quality": {"name": "WEBDL-1080p"}}, "size": 2_000_000_000}
            for i, (season, ep, _) in enumerate(s["episodes"])]


@arr.get("/api/v3/series")
def sonarr_series():
    return [{"id": 1, "title": s["title"], "year": s["year"], "tvdbId": int(s["tvdb"]), "monitored": True, "qualityProfileId": 1,
             "titleSlug": s["title"].lower(), "path": f"/tv/{s['title']}", "statistics": {"episodeFileCount": 3}} for s in SHOWS]


muxarr = FastAPI()
MUX = {"conversions": [{"id": 2, "name": "Dune", "state": "Failed", "progress": 40, "sizeDifference": 0,
                         "filePath": "/media/movies/Dune (2021)/Dune (2021).mkv"},
                        {"id": 1, "name": "Arrival", "state": "Completed", "progress": 100, "sizeDifference": 0,
                         "filePath": "/media/movies/Arrival (2016)/Arrival (2016).mkv"}]}


@muxarr.get("/api/stats")
def mux_stats():
    return {"appVersion": "0.9.0-mock"}


@muxarr.post("/api/webhook")
async def mux_webhook(request: Request):
    body = await request.json()
    path = (body.get("movieFile") or body.get("episodeFile") or {}).get("path")
    MUX["conversions"].insert(0, {"id": max([c["id"] for c in MUX["conversions"]] or [0]) + 1, "name": path, "state": "Completed", "progress": 100,
                                  "sizeDifference": 1000, "filePath": "/media" + (path or "")})
    return {"ok": True}


@muxarr.get("/api/conversions")
def mux_conversions(filePath: str | None = None, page: int = 1):
    items = sorted([c for c in MUX["conversions"] if not filePath or c["filePath"] == filePath], key=lambda c: -c["id"])
    return {"page": 1, "pageSize": 25, "totalItems": len(items), "totalPages": 1, "items": items[:25]}


@muxarr.post("/api/queue")
def mux_queue(filter: str = "any"):
    return {"queued": 3, "skipped": 1}


# ---- Lingarr: version and the content translation Bazarr uses. "Translates" by marking each line.
lingarr = FastAPI()
LG = {"calls": []}


@lingarr.get("/api/version")
def lg_version():
    return {"newVersion": False, "isDevelopment": False, "currentVersion": "1.0.0-mock", "latestVersion": "1.0.0-mock"}


@lingarr.post("/api/translate/content")
async def lg_content(request: Request):
    body = await request.json()
    LG["calls"].append({k: body.get(k) for k in ("arrMediaId", "mediaType", "sourceLanguage", "targetLanguage")})
    words = {"I": "Jag", "you": "du", "told": "sa ju", "so": "det", "not": "inte", "going": "går", "anywhere": "någonstans"}
    out = []
    for ln in body.get("lines", []):
        t = " ".join(words.get(w.strip(".,!?"), w) for w in ln["line"].split(" "))
        out.append({"position": ln["position"], "line": t})
    return out


# ---- Bazarr: just enough to test status, locks (language profile), searches and downloads.
bazarr = FastAPI()
BZ = {"profiles": [{"profileId": 1, "name": "Swedish + English", "items": [{"language": "sv", "forced": "False", "hi": "False"},
                                                                       {"language": "en", "forced": "False", "hi": "False"}]}],
      "movies": {}, "series": {}, "history": {}}


def _bz_movie_file(rid: int) -> str | None:
    """The movie file Radarr has for this id, as Bazarr sees it (same root as Radarr: /movies)."""
    for i, m in enumerate(MOVIES):
        if (rid == 50 and m["title"] == "Dune") or (i + 1 == rid and m.get("tmdb") and m["title"] != "Dune"):
            return f"/movies/{m['file']}"
    return None


def _bz_local(path: str) -> str:
    return os.path.join(MEDIA, path[len("/movies/"):]) if path.startswith("/movies/") else path


def _bz_sidecars(rid: int) -> list[dict]:
    video = _bz_movie_file(rid)
    if not video:
        return [{"code2": "sv", "path": f"/movies/{rid}.sv.srt", "forced": False, "hi": False}]
    folder, stem = os.path.dirname(video), os.path.splitext(os.path.basename(video))[0]
    out = []
    try:
        names = sorted(os.listdir(_bz_local(folder)))
    except OSError:
        names = []
    for n in names:
        if not n.startswith(stem + ".") or not n.lower().endswith((".srt", ".ass", ".ssa", ".sub", ".sup", ".vtt")):
            continue
        parts = n[len(stem) + 1:].lower().split(".")[:-1]
        lang = next((x for x in parts if len(x) in (2, 3) and x.isalpha() and x not in ("hi", "cc")), None)
        if lang:
            out.append({"code2": lang[:2], "path": f"{folder}/{n}", "forced": "forced" in parts,
                        "hi": "hi" in parts or "sdh" in parts or "cc" in parts, "file_size": os.path.getsize(_bz_local(f"{folder}/{n}"))})
    return out


def _bz_movie(rid: int) -> dict:
    m = BZ["movies"].setdefault(rid, {"radarrId": rid, "title": f"Movie {rid}", "profileId": 1,
                                      "missing_subtitles": [{"code2": "en", "forced": False, "hi": False}]})
    m["subtitles"] = _bz_sidecars(rid)
    return m


def _bz_form(request_form, request_query):
    out = dict(request_query)
    out.update({k: v for k, v in request_form.items()})
    return out


@bazarr.get("/api/system/status")
def bz_status():
    return {"data": {"bazarr_version": "1.5.0-mock"}}


@bazarr.get("/api/system/languages/profiles")
def bz_profiles():
    return BZ["profiles"]


@bazarr.get("/api/movies")
def bz_movies(request: Request):
    ids = [int(x) for x in request.query_params.getlist("radarrid[]")]
    return {"data": [_bz_movie(i) for i in ids], "total": len(ids)}


@bazarr.post("/api/movies")
async def bz_movies_profile(request: Request):
    form = _bz_form(await request.form(), request.query_params)
    m = _bz_movie(int(form["radarrid"]))
    m["profileId"] = None if form["profileid"] in ("none", "", "None") else int(form["profileid"])
    m["missing_subtitles"] = [] if m["profileId"] is None else [{"code2": "en", "forced": False, "hi": False}]
    return Response(status_code=204)


@bazarr.patch("/api/movies")
@bazarr.patch("/api/series")
def bz_scan_disk():
    return Response(status_code=204)


@bazarr.delete("/api/movies/subtitles")
async def bz_movie_delete(request: Request):
    """Like Bazarr: the path must be one of the movie's known subtitles; the file is removed and logged."""
    form = _bz_form(await request.form(), request.query_params)
    for k in ("radarrid", "language", "forced", "hi", "path"):
        if k not in form:
            return Response(f"Missing {k}", status_code=400)
    rid = int(form["radarrid"])
    if form["path"] not in {x["path"] for x in _bz_sidecars(rid)}:
        return Response("Subtitles file not found or permission issue.", status_code=500)
    os.remove(_bz_local(form["path"]))
    _bz_hist(("m", rid)).insert(0, {
        "action": 2, "language": {"code2": form["language"]}, "timestamp": "just now", "provider": None, "score": None,
        "description": f"{form['language']} subtitles deleted from disk.", "subtitles_path": form["path"]})
    return Response(status_code=204)


@bazarr.get("/api/series")
def bz_series(request: Request):
    ids = [int(x) for x in request.query_params.getlist("seriesid[]")]
    return {"data": [BZ["series"].setdefault(i, {"sonarrSeriesId": i, "profileId": 1, "missing_subtitles": [], "subtitles": []}) for i in ids]}


@bazarr.post("/api/series")
async def bz_series_profile(request: Request):
    form = _bz_form(await request.form(), request.query_params)
    sr = BZ["series"].setdefault(int(form["seriesid"]), {"sonarrSeriesId": int(form["seriesid"]), "profileId": 1})
    sr["profileId"] = None if form["profileid"] in ("none", "", "None") else int(form["profileid"])
    return Response(status_code=204)


@bazarr.get("/api/episodes")
def bz_episodes(request: Request):
    ids = [int(x) for x in request.query_params.getlist("episodeid[]")]
    return {"data": [{"sonarrEpisodeId": i, "subtitles": [{"code2": "sv", "path": f"/tv/{i}.sv.srt"}], "missing_subtitles": []} for i in ids]}


def _bz_hist(key):
    if FINDS is not None:
        return BZ["history"].setdefault(key, [])
    return BZ["history"].setdefault(key, [{"action": 1, "timestamp": "2026-11-02 21:14", "language": {"code2": "sv"},
                                           "provider": "opensubtitlescom", "score": "92.5%", "upgradable": True,
                                           "description": "Swedish subtitles downloaded from opensubtitlescom with a score of 92.5%.",
                                           "matches": ["title", "year", "source"], "dont_matches": ["release_group"]}])


@bazarr.post("/_test/history")
async def bz_test_history(request: Request):
    """Replace one movie's history, for tests: {"radarrid": 1, "entries": [{...}]}."""
    d = await request.json()
    BZ["history"][("m", int(d["radarrid"]))] = d["entries"]
    return {"ok": True}


@bazarr.get("/api/movies/history")
def bz_movie_history(radarrid: int, length: int = -1):
    h = _bz_hist(("m", radarrid))
    for e in h:   # like Bazarr: the file each download wrote
        if e.get("score") and not e.get("subtitles_path"):
            lang = (e.get("language") or {}).get("code2")
            e["subtitles_path"] = next((x["path"] for x in _bz_sidecars(radarrid) if x["code2"] == lang and not x["hi"] and not x["forced"]), None)
    return {"data": h[:length] if length > 0 else h, "total": len(h)}


@bazarr.get("/api/episodes/history")
def bz_episode_history(episodeid: int, length: int = -1):
    h = _bz_hist(("e", episodeid))
    return {"data": h[:length] if length > 0 else h, "total": len(h)}


def _bz_save(rid: int, find: dict, action: int):
    path = os.path.splitext(_bz_movie_file(rid))[0] + ".sv.srt"
    with open(_bz_local(path), "w") as f:
        f.write(find["text"])
    _bz_hist(("m", rid)).insert(0, {"action": action, "timestamp": "2026-12-20 23:30", "language": {"code2": "sv"}, "provider": "opensubtitlescom",
                                    "score": f"{find['score']}%", "upgradable": True, "description": "", "matches": [], "dont_matches": [],
                                    "subtitles_path": path})


@bazarr.patch("/api/movies/subtitles")
@bazarr.patch("/api/episodes/subtitles")
async def bz_download_language(request: Request):
    form = _bz_form(await request.form(), request.query_params)
    key = ("m", int(form["radarrid"])) if "radarrid" in form else ("e", int(form["episodeid"]))
    if FINDS is not None:
        best = next((f for f in FINDS.get(form.get("radarrid", ""), []) if f["score"] >= 80), None)
        if best and form["language"] == "sv":
            _bz_save(int(form["radarrid"]), best, 1)
        return Response(status_code=204)
    if form["language"] == "sv":        # pretend a better Swedish subtitle exists, nothing for other languages
        _bz_hist(key).insert(0, {"action": 4, "timestamp": "2026-12-11 23:30", "language": {"code2": "sv"},
                                 "provider": "podnapisi", "score": "96.0%", "upgradable": False,
                                 "description": "Swedish subtitles upgraded", "matches": [], "dont_matches": []})
    return Response(status_code=204)


@bazarr.get("/api/providers/movies")
@bazarr.get("/api/providers/episodes")
def bz_manual(radarrid: int | None = None, episodeid: int | None = None):
    if FINDS is not None:
        return {"data": [{"provider": "opensubtitlescom", "language": "sv", "score": f["score"], "hearing_impaired": "False", "forced": "False",
                          "release_info": [f["release"]], "matches": ["title"], "dont_matches": ["release_group"], "original_format": "False",
                          "subtitle": f"{radarrid}:{k}"} for k, f in enumerate(FINDS.get(str(radarrid), []))]}
    return {"data": [
        {"provider": "opensubtitlescom", "language": "sv", "score": 96, "orig_score": 115, "hearing_impaired": "False",
         "forced": "False", "release_info": ["Movie.2016.2160p.UHD.BluRay.x265-GRP"], "matches": ["title", "year", "source", "release_group"],
         "dont_matches": [], "uploader": "someone", "url": "https://example.invalid/1", "original_format": "False", "subtitle": "pickled-1"},
        {"provider": "podnapisi", "language": "sv", "score": 71, "orig_score": 85, "hearing_impaired": "True",
         "forced": "False", "release_info": ["Movie.2016.1080p.WEB-DL"], "matches": ["title", "year"],
         "dont_matches": ["source", "resolution", "release_group"], "uploader": None, "url": None, "original_format": "False", "subtitle": "pickled-2"}]}


@bazarr.post("/api/providers/movies")
@bazarr.post("/api/providers/episodes")
async def bz_manual_download(request: Request):
    form = _bz_form(await request.form(), request.query_params)
    key = ("m", int(form["radarrid"])) if "radarrid" in form else ("e", int(form["episodeid"]))
    if FINDS is not None:
        rid, k = form["subtitle"].split(":")
        _bz_save(int(rid), FINDS[rid][int(k)], 3)
        return Response(status_code=204)
    _bz_hist(key).insert(0, {"action": 3, "timestamp": "2026-12-11 23:31", "language": {"code2": "sv"},
                             "provider": form["provider"], "score": "", "upgradable": False,
                             "description": "Manually downloaded", "matches": [], "dont_matches": []})
    return Response(status_code=204)


# ---------------------------------------------------------------- Posterizarr (Web UI API)

posterizarr = FastAPI()
# Asset tree with LibraryFolders on: <Plex library>/<folder name>/<file>.  file → colour.
PZ_ASSETS: dict[str, str] = {
    "Movies/Arrival (2016)/poster.jpg": "#2b4a6f", "Movies/Arrival (2016)/background.jpg": "#40566b",
    "TV Shows/Severance/poster.jpg": "#1f6f5c", "TV Shows/Severance/Season01.jpg": "#6f1f3c",
}
PZ = {"running": False, "replaced": []}


def _pz_auth(request: Request):
    if not (request.headers.get("X-API-Key") or request.query_params.get("api_key")):
        raise HTTPException(401, "API key required")


def _jpeg(colour: str, label: str, w=400, h=600) -> bytes:
    import io
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (w, h), colour)
    ImageDraw.Draw(img).text((16, h - 40), label[:40], fill="white")
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    return buf.getvalue()


@posterizarr.get("/api/status")
def pz_status(request: Request):
    _pz_auth(request)
    return {"running": PZ["running"]}


@posterizarr.get("/api/folder-view/browse")
def pz_browse(request: Request, path: str | None = None):
    _pz_auth(request)
    prefix = (path.strip("/") + "/") if path else ""
    names = {}
    for p in PZ_ASSETS:
        if p.startswith(prefix):
            rest = p[len(prefix):].split("/")
            names[rest[0]] = "folder" if len(rest) > 1 else "asset"
    if path and not names:
        raise HTTPException(404, "Folder not found")
    items = [{"type": t, "name": n, "path": prefix + n, "modified": 1765000000 + len(PZ["replaced"]),
              **({"url": f"/poster_assets/{prefix}{n}", "asset_type": "background" if "background" in n else
                  "season" if n.startswith("Season") else "poster", "size": 50000} if t == "asset" else {})}
             for n, t in sorted(names.items())]
    return {"success": True, "path": prefix.rstrip("/"), "items": items}


@posterizarr.get("/poster_assets/{path:path}")
def pz_asset(path: str, request: Request):
    _pz_auth(request)
    if path not in PZ_ASSETS:
        raise HTTPException(404)
    return Response(_jpeg(PZ_ASSETS[path], path.split("/")[-1]), media_type="image/jpeg")


@posterizarr.get("/_preview/{n}.jpg")
def pz_preview(n: int):
    return Response(_jpeg(["#7a3", "#a37", "#37a", "#a73", "#3a7", "#73a"][n % 6], f"candidate {n}"), media_type="image/jpeg")


@posterizarr.post("/api/assets/fetch-replacements")
async def pz_fetch(request: Request):
    _pz_auth(request)
    body = await request.json()
    PZ["last_fetch"] = body
    mk = lambda n, src, lang: {"source": src, "url": f"http://localhost:8000/_preview/{n}.jpg",
                               "original_url": f"http://localhost:8000/_preview/{n}.jpg", "language": lang,
                               "vote_average": 5.0 + n / 2, "width": 2000, "height": 3000}
    return {"success": True, "results": {"tmdb": [mk(1, "TMDB", "en"), mk(2, "TMDB", None), mk(3, "TMDB", "sv")],
                                         "tvdb": [mk(4, "TVDB", "en")] if body.get("media_type") == "tv" else [],
                                         "fanart": [mk(5, "Fanart.tv", "en")]}}


@posterizarr.post("/api/assets/replace-from-url")
def pz_replace(request: Request):
    _pz_auth(request)
    q = dict(request.query_params)
    if PZ["running"] and q.get("add_to_queue") != "true":
        raise HTTPException(409, "Cannot replace assets while Posterizarr is running. Please wait or use 'Add to Queue'.")
    PZ["replaced"].append(q)
    if q.get("add_to_queue") == "true":
        return {"success": True, "queued": True, "message": "Asset replacement added to queue", "queue_id": len(PZ["replaced"])}
    PZ_ASSETS[q["asset_path"]] = "#b8860b"
    return {"success": True, "message": "Asset replaced successfully", "path": q["asset_path"], "queued": False}


@posterizarr.post("/_test/running")
def pz_running(on: bool = True):
    PZ["running"] = on
    return PZ


@posterizarr.get("/_test/replaced")
def pz_replaced():
    return PZ


if __name__ == "__main__":
    import threading
    threading.Thread(target=lambda: uvicorn.run(posterizarr, port=8000, log_level="warning"), daemon=True).start()
    threading.Thread(target=lambda: uvicorn.run(muxarr, port=8183, log_level="warning"), daemon=True).start()
    threading.Thread(target=lambda: uvicorn.run(arr, port=7878, log_level="warning"), daemon=True).start()
    threading.Thread(target=lambda: uvicorn.run(bazarr, port=6767, log_level="warning"), daemon=True).start()
    threading.Thread(target=lambda: uvicorn.run(lingarr, port=9876, log_level="warning"), daemon=True).start()
    uvicorn.run(plex, port=32400, log_level="warning")
