"""Posters through Posterizarr: see a title's artwork, search for another, and let Posterizarr replace it.

Curatarr does none of the image work. It finds the title's folder in Posterizarr's asset tree
(<Plex library>/<the title's folder name>/poster.jpg, background.jpg, Season01.jpg …, the layout
Posterizarr uses with LibraryFolders on), asks Posterizarr for candidates (TMDB, TVDB, Fanart.tv, by
the title's ids), and hands the chosen one to Posterizarr's Asset Replacer. With "Posterizarr style"
Posterizarr runs it through Manual Mode – its text, overlays and borders – and uploads it to Plex
itself (when Upload2Plex is on in Posterizarr). Everything goes through Posterizarr's API with an API
key made in Posterizarr (Settings → API keys); no folder needs to be mounted in Curatarr.
"""
from __future__ import annotations

import re
from pathlib import PurePosixPath
from urllib.parse import quote

from . import db, events, library
from .clients.base import ServiceError
from .clients.services import client_for

SEASON_RE = re.compile(r"^(season|säsong|staffel|saison|temporada|specials)\b", re.I)


async def _client():
    conns = await library.connections("posterizarr")
    if not conns:
        raise LookupError("Add Posterizarr under Settings → Connections (URL and an API key made in Posterizarr)")
    return client_for(conns[0])


async def _section_title(key: str | None) -> str | None:
    for s in await db.get_setting("plex_sections") or []:
        if str(s.get("key")) == str(key):
            return s.get("title")
    conn = await library.plex_connection()
    if conn:
        try:
            for s in await client_for(conn).sections():
                if str(s["key"]) == str(key):
                    return s.get("title")
        except ServiceError:
            pass
    return None


async def _title(item_id: int) -> tuple[dict, dict | None]:
    """(the movie or series, the episode/season context or None)."""
    it = await db.fetchone("SELECT * FROM item WHERE id=?", (item_id,))
    if not it:
        raise LookupError("No such title")
    if it["kind"] in ("episode", "season") and it.get("parent_id"):
        show = await db.fetchone("SELECT * FROM item WHERE id=?", (it["parent_id"],))
        return show, it
    return it, None


async def _folder_name(top: dict) -> str | None:
    """The title's folder on disk, as Plex sees it – the name Posterizarr gives its asset folder."""
    if top["kind"] == "movie":
        f = await db.fetchone("SELECT plex_path FROM media_file WHERE item_id=? LIMIT 1", (top["id"],))
        return PurePosixPath(f["plex_path"]).parent.name if f else None
    f = await db.fetchone("SELECT mf.plex_path FROM media_file mf JOIN item e ON e.id=mf.item_id WHERE e.parent_id=? LIMIT 1",
                          (top["id"],))
    if not f:
        return None
    p = PurePosixPath(f["plex_path"]).parent
    return p.parent.name if SEASON_RE.match(p.name) else p.name


async def _browse(client, path: str | None) -> list[dict] | None:
    try:
        data = await client.get("/api/folder-view/browse", params={"path": path} if path else None)
    except ServiceError as exc:
        if any(f"answered {c}" in str(exc) for c in (400, 404)):
            return None
        raise
    return (data or {}).get("items") if (data or {}).get("success", True) else None


async def locate(item_id: int) -> dict:
    """Where the title's artwork lives in Posterizarr, and what's there."""
    client = await _client()
    top, sub = await _title(item_id)
    folder = await _folder_name(top)
    library_name = await _section_title(top.get("plex_section"))
    if not folder:
        raise LookupError("No file for this title, so its folder isn't known")
    tried = []
    items = None
    for lib in [library_name] if library_name else []:
        tried.append(f"{lib}/{folder}")
        items = await _browse(client, f"{lib}/{folder}")
    if items is None:
        # The asset library may be named differently from the Plex library: look in each.
        for entry in await _browse(client, None) or []:
            if entry.get("type") == "folder" and entry["name"] != library_name:
                found = await _browse(client, f"{entry['name']}/{folder}")
                if found is not None:
                    library_name, items = entry["name"], found
                    break
    base = f"{library_name}/{folder}" if library_name else folder
    assets = [{"name": a["name"], "path": a["path"], "type": a.get("asset_type") or "poster", "modified": a.get("modified"),
               "size": a.get("size"), "image": f"/api/posterizarr/image?path={quote(a['path'])}&t={int(a.get('modified') or 0)}"}
              for a in items or [] if a.get("type") == "asset"]
    seasons = []
    if top["kind"] == "show":
        seasons = [r["season"] for r in await db.fetchall(
            "SELECT DISTINCT season FROM item WHERE parent_id=? AND kind='episode' AND season IS NOT NULL ORDER BY season", (top["id"],))]
    return {"found": items is not None, "library": library_name, "folder": folder, "base": base, "assets": assets,
            "kind": top["kind"], "seasons": seasons, "season": sub.get("season") if sub else None, "tried": tried}


def _asset_type(file: str) -> str:
    if file == "background.jpg":
        return "background"
    if re.match(r"^Season\d+\.jpg$", file):
        return "season"
    if re.match(r"^S\d+E\d+\.jpg$", file):
        return "titlecard"
    return "poster"


def _check_file(file: str):
    if not re.fullmatch(r"poster\.jpg|background\.jpg|Season\d{1,3}\.jpg", file):
        raise ValueError("Choose the poster, the background or a season poster")


async def search(item_id: int, file: str) -> dict:
    """Candidates from TMDB, TVDB and Fanart.tv, found by Posterizarr by the title's ids."""
    _check_file(file)
    client = await _client()
    top, _ = await _title(item_id)
    where = await locate(item_id)
    body = {"asset_path": f"{where['base']}/{file}", "media_type": "movie" if top["kind"] == "movie" else "tv",
            "asset_type": _asset_type(file), "tmdb_id": top.get("tmdb_id"), "tvdb_id": top.get("tvdb_id"),
            "imdb_id": top.get("imdb_id"), "title": top.get("title"), "year": top.get("year")}
    m = re.match(r"^Season(\d+)\.jpg$", file)
    if m:
        body["season_number"] = int(m.group(1))
    data = await client.request("POST", "/api/assets/fetch-replacements", json={k: v for k, v in body.items() if v is not None},
                                timeout=120, item_id=item_id, log=True, describe=f"Posterizarr: find {_asset_type(file)}s")
    res = (data or {}).get("results") or {}
    out = []
    for source in ("tmdb", "tvdb", "fanart"):
        for r in res.get(source) or []:
            if r.get("original_url") or r.get("url"):
                out.append({"source": r.get("source") or source.upper(), "preview": r.get("url") or r.get("original_url"),
                            "url": r.get("original_url") or r.get("url"), "language": r.get("language"),
                            "votes": r.get("vote_average"), "width": r.get("width"), "height": r.get("height")})
    return {"results": out, "asset_path": body["asset_path"], "where": where}


async def replace(item_id: int, file: str, image_url: str, styled: bool = True) -> dict:
    """Let Posterizarr replace the artwork. Styled: through Manual Mode (text, overlays, upload to Plex)."""
    _check_file(file)
    if not re.match(r"^https?://", image_url or ""):
        raise ValueError("Pick an image from the search")
    client = await _client()
    top, _ = await _title(item_id)
    where = await locate(item_id)
    params = {"asset_path": f"{where['base']}/{file}", "image_url": image_url, "process_with_overlays": str(styled).lower(),
              "asset_type": _asset_type(file), "mediaType": "movie" if top["kind"] == "movie" else "tv",
              "add_to_queue": "false", "start_when_idle": "false"}
    if styled:
        params.update(folder_name=where["folder"], library_name=where["library"] or "", title_text=top.get("title") or "")
        m = re.match(r"^Season(\d+)\.jpg$", file)
        if m:
            n = int(m.group(1))
            params["season_number"] = "Specials" if n == 0 else f"Season {n}"
    params = {k: v for k, v in params.items() if v != ""}
    what = {"poster": "poster", "background": "background", "season": "season poster"}[_asset_type(file)]
    try:
        data = await client.request("POST", "/api/assets/replace-from-url", params=params, timeout=120, item_id=item_id, log=True,
                                    describe=f"Posterizarr: replace the {what}")
        queued = False
    except ServiceError as exc:
        if "answered 409" not in str(exc):
            raise
        # Posterizarr is busy with a run: queue it to start as soon as it's idle.
        params.update(add_to_queue="true", start_when_idle="true")
        data = await client.request("POST", "/api/assets/replace-from-url", params=params, timeout=60, item_id=item_id, log=True,
                                    describe=f"Posterizarr: queue the {what} (a run is going)")
        queued = True
    await events.log("posterizarr", f"New {what} handed to Posterizarr" + (" (queued until its run is done)" if queued else "")
                     + ("; it adds its text and overlays and uploads it to Plex" if styled else ""), level="success", item_id=item_id)
    return {"ok": True, "queued": queued or bool((data or {}).get("queued")), "message": (data or {}).get("message")}


async def image(path: str) -> tuple[bytes, str]:
    """An asset image from Posterizarr, for showing next to Plex's poster."""
    if not path or ".." in path.split("/") or path.startswith("/"):
        raise ValueError("Bad path")
    client = await _client()
    data = await client.get(f"/poster_assets/{quote(path, safe='/')}", timeout=60)
    if isinstance(data, (dict, list)) or data is None:
        raise LookupError("No image")
    ext = path.rsplit(".", 1)[-1].lower()
    return data, {"png": "image/png", "webp": "image/webp"}.get(ext, "image/jpeg")
