"""Clients for Plex, Radarr, Sonarr, Bazarr and Posterizarr."""
from .base import ServiceClient, ServiceError


class PlexClient(ServiceClient):
    kind = "plex"
    auth_header = "X-Plex-Token"

    def headers(self):
        h = super().headers()
        h["X-Plex-Client-Identifier"] = "curatarr"
        h["X-Plex-Product"] = "Curatarr"
        return h

    async def test(self):
        data = await self.get("/identity")
        info = (data or {}).get("MediaContainer", {})
        # /identity does not require a token, so confirm the token on a protected path.
        await self.get("/library/sections")
        return f"Plex {info.get('version', '')}".strip()

    async def sections(self):
        data = await self.get("/library/sections")
        return data["MediaContainer"].get("Directory", [])

    async def section_items(self, key, type_=None, page_size=500):
        """Yield all items of a section, page by page."""
        start = 0
        while True:
            params = {"includeGuids": 1, "X-Plex-Container-Start": start, "X-Plex-Container-Size": page_size}
            if type_:
                params["type"] = type_
            data = await self.get(f"/library/sections/{key}/all", params=params, timeout=120)
            mc = data["MediaContainer"]
            rows = mc.get("Metadata", [])
            for row in rows:
                yield row
            start += len(rows)
            total = mc.get("totalSize", mc.get("size", 0))
            if not rows or start >= total:
                break

    async def history(self, since: int = 0, page_size: int = 500):
        """Every account's plays, newest first, after `since` (epoch seconds)."""
        start = 0
        while True:
            params = {"sort": "viewedAt:desc", "X-Plex-Container-Start": start, "X-Plex-Container-Size": page_size}
            if since:
                params["viewedAt>"] = since
            data = await self.get("/status/sessions/history/all", params=params, timeout=120)
            mc = data["MediaContainer"]
            rows = mc.get("Metadata", []) or []
            for row in rows:
                yield row
            start += len(rows)
            if not rows or start >= mc.get("totalSize", mc.get("size", 0)):
                break

    async def metadata(self, rating_key):
        data = await self.get(f"/library/metadata/{rating_key}", params={"includeGuids": 1})
        rows = data["MediaContainer"].get("Metadata", [])
        return rows[0] if rows else None

    async def edit(self, rating_key, fields: dict, *, locks: dict, tags: dict | None = None, current_tags=None, **log):
        """fields: {'title': 'x'}; locks: {'title': True}; tags: {'genre': ['Drama', ...]} (full new list)."""
        params = {}
        for name, value in fields.items():
            params[f"{name}.value"] = "" if value is None else value
        for name, locked in locks.items():
            params[f"{name}.locked"] = 1 if locked else 0
        for tag, values in (tags or {}).items():
            for i, v in enumerate(values):
                params[f"{tag}[{i}].tag.tag"] = v
            removed = [t for t in (current_tags or {}).get(tag, []) if t not in values]
            if removed:
                params[f"{tag}[].tag.tag-"] = ",".join(removed)
        return await self.request("PUT", f"/library/metadata/{rating_key}", params=params, log=True, **log)

    async def matches(self, rating_key, *, title=None, year=None, language=None, agent=None):
        params = {"manual": 1}
        if title is not None:
            params["title"] = title
        if year is not None:
            params["year"] = year
        if language:
            params["language"] = language
        if agent:
            params["agent"] = agent
        data = await self.get(f"/library/metadata/{rating_key}/matches", params=params, timeout=60)
        return (data or {}).get("MediaContainer", {}).get("SearchResult", []) or []

    async def fix_match(self, rating_key, guid, name, year=None, **log):
        params = {"guid": guid, "name": name}
        if year:
            params["year"] = year
        return await self.request("PUT", f"/library/metadata/{rating_key}/match", params=params, log=True, **log)

    async def analyze(self, rating_key, **log):
        """Make Plex read the media file again (codecs, colour, streams)."""
        return await self.request("PUT", f"/library/metadata/{rating_key}/analyze", log=True, **log)

    async def refresh(self, rating_key, **log):
        return await self.request("PUT", f"/library/metadata/{rating_key}/refresh", log=True, **log)

    async def image(self, path, width=None, height=None):
        if width:
            return await self.get("/photo/:/transcode", params={
                "url": path, "width": width, "height": height or int(width * 1.5), "minSize": 1, "upscale": 1})
        return await self.get(path)


class RadarrClient(ServiceClient):
    kind = "radarr"

    async def test(self):
        data = await self.get("/api/v3/system/status")
        return f"Radarr {data.get('version', '')}"

    async def movies(self):
        return await self.get("/api/v3/movie", timeout=120)

    async def root_folders(self):
        return await self.get("/api/v3/rootfolder")

    async def movie(self, movie_id):
        return await self.get(f"/api/v3/movie/{movie_id}")

    async def quality_profiles(self):
        return await self.get("/api/v3/qualityprofile")

    async def releases(self, movie_id, **log):
        return await self.request("GET", "/api/v3/release", params={"movieId": movie_id}, timeout=240, log=True, **log)

    async def grab(self, guid, indexer_id, **log):
        return await self.request("POST", "/api/v3/release", json={"guid": guid, "indexerId": indexer_id}, timeout=60, log=True, **log)

    async def delete_file(self, file_id, **log):
        return await self.request("DELETE", f"/api/v3/moviefile/{file_id}", log=True, **log)

    async def queue_for(self, movie_id):
        return await self.get("/api/v3/queue", params={"movieIds": movie_id, "includeMovie": False, "pageSize": 50})

    async def history_for(self, movie_id):
        return await self.get("/api/v3/history/movie", params={"movieId": movie_id})


class SonarrClient(ServiceClient):
    kind = "sonarr"

    async def test(self):
        data = await self.get("/api/v3/system/status")
        return f"Sonarr {data.get('version', '')}"

    async def series(self):
        return await self.get("/api/v3/series", timeout=120)

    async def one_series(self, series_id):
        return await self.get(f"/api/v3/series/{series_id}")

    async def episode_files(self, series_id):
        return await self.get("/api/v3/episodefile", params={"seriesId": series_id})

    async def quality_profiles(self):
        return await self.get("/api/v3/qualityprofile")

    async def releases(self, *, episode_id=None, series_id=None, season=None, **log):
        params = {"episodeId": episode_id} if episode_id else {"seriesId": series_id, "seasonNumber": season}
        return await self.request("GET", "/api/v3/release", params=params, timeout=240, log=True, **log)

    async def grab(self, guid, indexer_id, **log):
        return await self.request("POST", "/api/v3/release", json={"guid": guid, "indexerId": indexer_id}, timeout=60, log=True, **log)

    async def delete_file(self, file_id, **log):
        return await self.request("DELETE", f"/api/v3/episodefile/{file_id}", log=True, **log)

    async def queue_for(self, series_id):
        return await self.get("/api/v3/queue", params={"seriesIds": series_id, "pageSize": 100})

    async def history_for(self, series_id):
        return await self.get("/api/v3/history/series", params={"seriesId": series_id})

    async def episodes(self, series_id):
        return await self.get("/api/v3/episode", params={"seriesId": series_id})

    async def root_folders(self):
        return await self.get("/api/v3/rootfolder")


class BazarrClient(ServiceClient):
    kind = "bazarr"
    auth_header = "X-API-KEY"

    async def test(self):
        data = await self.get("/api/system/status")
        status = (data or {}).get("data", data) or {}
        return f"Bazarr {status.get('bazarr_version', '')}".strip()


class PosterizarrClient(ServiceClient):
    kind = "posterizarr"

    async def test(self):
        await self.get("/api/status")
        return "Posterizarr"


class MuxarrClient(ServiceClient):
    kind = "muxarr"

    async def test(self):
        data = await self.get("/api/stats")
        return f"Muxarr {data.get('appVersion', '')}".strip()

    async def webhook(self, payload: dict, **log):
        """Same call Radarr/Sonarr make on import: Muxarr processes just that file."""
        return await self.request("POST", "/api/webhook", json=payload, log=True, **log)

    async def queue_all(self, filter_="any", **log):
        return await self.request("POST", "/api/queue", params={"filter": filter_}, log=True, **log)

    async def conversions(self, file_path=None, page=None):
        params = {}
        if file_path:
            params["filePath"] = file_path
        if page:
            params["page"] = page
        return await self.get("/api/conversions", params=params or None)


class LingarrClient(ServiceClient):
    kind = "lingarr"

    async def test(self):
        data = await self.get("/api/version")
        return f"Lingarr {(data or {}).get('currentVersion', '')}".strip()

    async def translate_content(self, payload: dict, **log):
        """Lines in, translated lines out (the call Bazarr uses). Lingarr gives up after 30 minutes."""
        return await self.request("POST", "/api/translate/content", json=payload, timeout=1920, log=True, **log)


CLIENTS = {
    "plex": PlexClient,
    "radarr": RadarrClient,
    "sonarr": SonarrClient,
    "bazarr": BazarrClient,
    "posterizarr": PosterizarrClient,
    "muxarr": MuxarrClient,
    "lingarr": LingarrClient,
}

KINDS = list(CLIENTS)


def client_for(conn: dict) -> ServiceClient:
    return CLIENTS[conn["kind"]](conn)
