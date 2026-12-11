"""Work out path mappings by comparing the paths Plex reports with what exists under /media."""
import os
import random
from collections import Counter
from pathlib import PurePosixPath

from . import db

MEDIA_ROOT = os.environ.get("CURATARR_MEDIA", "/media")


def _candidate(plex_path: str, root: str) -> str | None:
    """The Plex-side prefix that, replaced by root, makes this file exist. Longest overlap wins."""
    parts = PurePosixPath(plex_path).parts   # ('/', 'data', 'media', 'movies', ...)
    for k in range(0, len(parts) - 1):
        if os.path.exists(PurePosixPath(root, *parts[k + 1:])):
            return str(PurePosixPath(*parts[:k + 1]))
    return None


async def detect(sample_size=300) -> dict:
    rows = await db.fetchall("SELECT plex_path FROM media_file")
    if not rows:
        return {"mappings": [], "checked": 0, "resolved": 0}
    paths = [r["plex_path"] for r in rows]
    sample = random.sample(paths, min(sample_size, len(paths)))
    found = Counter()
    for p in sample:
        prefix = _candidate(p, MEDIA_ROOT)
        if prefix:
            found[prefix] += 1
    # Keep prefixes backed by real evidence; one stray hit isn't a mapping.
    mappings = [{"from": prefix, "to": MEDIA_ROOT} for prefix, n in found.most_common() if n >= max(2, len(sample) // 100)]
    return {"mappings": mappings, "checked": len(sample), "resolved": sum(found[m["from"]] for m in mappings)}
