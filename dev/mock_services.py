"""Fake Plex, Radarr and Sonarr for local development without a real server.

    python dev/make_media.py /tmp/curatarr-media
    python dev/mock_services.py /tmp/curatarr-media      # serves on :32400 (Plex) and :7878 (Arr)

Point Curatarr at http://localhost:32400 (token: dev) and http://localhost:7878 (key: dev) for both
Radarr and Sonarr.
"""
import io
import sys

import uvicorn  # dev only
from fastapi import FastAPI, Request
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
    row = _movie_row(m)
    e = EDITS.get(m["ratingKey"], {})
    row.update(e.get("values", {}))
    if "genres" in e:
        row["Genre"] = [{"tag": g} for g in e["genres"]]
    if "match" in e:
        row.update(e["match"])
    row["Field"] = [{"name": n, "locked": True} for n in e.get("locks", [])]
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


@arr.get("/api/v3/movie")
def radarr_movies():
    out = []
    for i, m in enumerate(MOVIES):
        if not m.get("tmdb"):
            continue
        if m["title"] == "Dune":
            # Wrong match: Radarr owns the Dune (2021) file as the 1984 film.
            out.append({"id": 50, "title": "Dune", "year": 1984, "tmdbId": 841, "titleSlug": "dune-1984",
                        "monitored": True, "path": f"/movies/{m['file'].rsplit('/', 1)[0]}", "hasFile": True,
                        "movieFile": {"path": f"/movies/{m['file']}", "quality": {"quality": {"name": "Bluray-2160p"}}}})
            continue
        out.append({"id": i + 1, "title": m["title"], "tmdbId": int(m["tmdb"]), "monitored": i != 1,
                    "path": f"/movies/{m['title']}", "hasFile": True,
                    "movieFile": {"path": f"/movies/{m['file']}",
                                  "quality": {"quality": {"name": "Bluray-2160p" if i == 2 else "Bluray-1080p"}}}})
    out.append({"id": 98, "title": "Wanted Only", "tmdbId": 2, "monitored": True, "hasFile": False})
    out.append({"id": 99, "title": "Downloaded Elsewhere", "year": 2020, "tmdbId": 3, "titleSlug": "downloaded-elsewhere",
                "monitored": True, "hasFile": True, "path": "/movies/movies/Downloaded Elsewhere (2020)",
                "movieFile": {"path": "/movies/movies/Downloaded Elsewhere (2020)/Downloaded Elsewhere (2020).mkv"}})
    for m in FOREIGN:   # managed by Radarr, lives in the excluded library
        out.append({"id": 300, "title": m["title"], "year": m["year"], "tmdbId": int(m["tmdb"]), "monitored": True,
                    "hasFile": True, "path": f"/movies/{m['file'].rsplit('/', 1)[0]}", "movieFile": {"path": f"/movies/{m['file']}"}})
    return out


@arr.get("/api/v3/rootfolder")
def rootfolders(request: Request):
    return [{"path": "/movies/movies", "unmappedFolders": [{"name": "Loose Folder (2010)",
                                                             "path": "/movies/movies/Loose Folder (2010)"}]}]


@arr.get("/api/v3/movie/{movie_id}")
def radarr_movie(movie_id: int):
    m = next((m for m in radarr_movies() if m["id"] == movie_id), None)
    if m:
        m = {**m, "overview": f"Radarr's overview of {m['title']}.", "genres": ["Science Fiction", "Adventure"],
             "certification": "PG-13", "studio": "Radarr Studio", "originalTitle": m["title"]}
    return m


@arr.get("/api/v3/series")
def sonarr_series():
    return [{"id": 1, "title": s["title"], "tvdbId": int(s["tvdb"]), "monitored": True,
             "path": f"/tv/{s['title']}"} for s in SHOWS]


muxarr = FastAPI()
MUX = {"conversions": []}


@muxarr.get("/api/stats")
def mux_stats():
    return {"appVersion": "0.9.0-mock"}


@muxarr.post("/api/webhook")
async def mux_webhook(request: Request):
    body = await request.json()
    path = (body.get("movieFile") or body.get("episodeFile") or {}).get("path")
    MUX["conversions"].insert(0, {"id": len(MUX["conversions"]) + 1, "name": path, "state": "Completed", "progress": 100,
                                  "sizeDifference": 1000, "filePath": "/media" + (path or "")})
    return {"ok": True}


@muxarr.get("/api/conversions")
def mux_conversions(filePath: str | None = None):
    items = [c for c in MUX["conversions"] if not filePath or c["filePath"] == filePath]
    return {"page": 1, "pageSize": 25, "totalItems": len(items), "totalPages": 1, "items": items[:25]}


@muxarr.post("/api/queue")
def mux_queue(filter: str = "any"):
    return {"queued": 3, "skipped": 1}


if __name__ == "__main__":
    import threading
    threading.Thread(target=lambda: uvicorn.run(muxarr, port=8183, log_level="warning"), daemon=True).start()
    threading.Thread(target=lambda: uvicorn.run(arr, port=7878, log_level="warning"), daemon=True).start()
    uvicorn.run(plex, port=32400, log_level="warning")
