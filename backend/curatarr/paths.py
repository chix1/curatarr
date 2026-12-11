"""Translate paths as Plex sees them into paths inside this container."""
import os
from pathlib import PurePosixPath


def map_path(plex_path: str, mappings: list[dict]) -> str | None:
    """Longest whole-component prefix wins. Returns None when the file isn't reachable here."""
    if not plex_path:
        return None
    best = None
    p = PurePosixPath(plex_path)
    for m in mappings or []:
        src = PurePosixPath(m.get("from", "").rstrip("/") or "/")
        try:
            rel = p.relative_to(src)
        except ValueError:
            continue
        if best is None or len(src.parts) > best[0]:
            best = (len(src.parts), str(PurePosixPath(m.get("to", "/")) / rel))
    if best:
        return best[1]
    return plex_path if os.path.exists(plex_path) else None
