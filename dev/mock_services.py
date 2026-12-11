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
SHOWS = [{"ratingKey": "201", "title": "Severance", "year": 2022, "tvdb": "371980", "color": "0x2c3e50",
          "episodes": [(1, 1, "Good News About Hell"), (1, 2, "Half Loop"), (2, 1, "Hello, Ms. Cobel")]}]

plex = FastAPI()
arr = FastAPI()


def guids(m):
    out = []
    for k in ("imdb", "tmdb", "tvdb"):
        if m.get(k):
            out.append({"id": f"{k}://{m[k]}"})
    return out


def movie_row(m):
    return {"ratingKey": m["ratingKey"], "type": "movie", "title": m["title"], "year": m["year"],
            "summary": f"Mock summary for {m['title']}.", "thumb": f"/library/metadata/{m['ratingKey']}/thumb/1",
            "art": f"/library/metadata/{m['ratingKey']}/art/1", "librarySectionID": 1,
            "guid": "local://104" if m.get("local") else f"plex://movie/{m['ratingKey']}", "Guid": guids(m),
            "Genre": [{"tag": "Science Fiction"}], "contentRating": "PG-13", "studio": "Mock Studio",
            "rating": 8.1, "audienceRating": 8.4, "addedAt": 1700000000 + int(m["ratingKey"]),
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


@plex.get("/identity")
def identity():
    return {"MediaContainer": {"version": "1.41.0-mock"}}


@plex.get("/library/sections")
def sections():
    return {"MediaContainer": {"Directory": [{"key": "1", "type": "movie", "title": "Movies"},
                                             {"key": "2", "type": "show", "title": "TV Shows"}]}}


@plex.get("/library/sections/{key}/all")
def section_all(key: str, request: Request):
    t = request.query_params.get("type")
    if key == "1":
        rows = [movie_row(m) for m in MOVIES]
    elif t == "4":
        rows = [e for s in SHOWS for e in episode_rows(s)]
    else:
        rows = [show_row(s) for s in SHOWS]
    return {"MediaContainer": {"size": len(rows), "totalSize": len(rows), "Metadata": rows}}


@plex.get("/library/metadata/{key}")
def metadata(key: str):
    for m in MOVIES:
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


@arr.get("/api/v3/system/status")
def arr_status():
    return {"version": "5.14.0-mock"}


@arr.get("/api/v3/movie")
def radarr_movies():
    out = []
    for i, m in enumerate(MOVIES):
        if not m.get("tmdb"):
            continue
        out.append({"id": i + 1, "title": m["title"], "tmdbId": int(m["tmdb"]), "monitored": i != 1,
                    "path": f"/movies/{m['title']}", "hasFile": True,
                    "movieFile": {"path": f"/movies/{m['file']}",
                                  "quality": {"quality": {"name": "Bluray-2160p" if i == 2 else "Bluray-1080p"}}}})
    out.append({"id": 99, "title": "Only In Radarr", "tmdbId": 1, "monitored": True, "hasFile": False})
    return out


@arr.get("/api/v3/series")
def sonarr_series():
    return [{"id": 1, "title": s["title"], "tvdbId": int(s["tvdb"]), "monitored": True,
             "path": f"/tv/{s['title']}"} for s in SHOWS]


if __name__ == "__main__":
    import threading
    threading.Thread(target=lambda: uvicorn.run(arr, port=7878, log_level="warning"), daemon=True).start()
    uvicorn.run(plex, port=32400, log_level="warning")
