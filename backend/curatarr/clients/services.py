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

    async def metadata(self, rating_key):
        data = await self.get(f"/library/metadata/{rating_key}", params={"includeGuids": 1})
        rows = data["MediaContainer"].get("Metadata", [])
        return rows[0] if rows else None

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


class SonarrClient(ServiceClient):
    kind = "sonarr"

    async def test(self):
        data = await self.get("/api/v3/system/status")
        return f"Sonarr {data.get('version', '')}"

    async def series(self):
        return await self.get("/api/v3/series", timeout=120)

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


CLIENTS = {
    "plex": PlexClient,
    "radarr": RadarrClient,
    "sonarr": SonarrClient,
    "bazarr": BazarrClient,
    "posterizarr": PosterizarrClient,
}

KINDS = list(CLIENTS)


def client_for(conn: dict) -> ServiceClient:
    return CLIENTS[conn["kind"]](conn)
