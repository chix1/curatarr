"""Who watched what: every account's plays from Plex's own history, read incrementally.

Plex keeps per-account views ("viewCount" on an item is only the owner's). Its history endpoint
lists every play on the server with the account; Curatarr stores the plays it hasn't seen yet after
each library sync, so Clean-up can ask "has anyone watched this?" and "when, last?".
"""
from __future__ import annotations

from datetime import datetime, timezone

from . import db

SCHEMA = """
CREATE TABLE IF NOT EXISTS watch_play (
    plex_key     TEXT NOT NULL,        -- the movie or episode
    show_key     TEXT,                 -- the series, for an episode
    account_id   INTEGER NOT NULL,
    viewed_at    INTEGER NOT NULL,
    UNIQUE (plex_key, account_id, viewed_at)
);
CREATE INDEX IF NOT EXISTS watch_play_show ON watch_play(show_key);
"""


async def sync(job=None) -> int:
    from . import library
    from .clients.services import client_for
    conn = await library.plex_connection()
    if not conn:
        return 0
    plex = client_for(conn)
    last = (await db.fetchone("SELECT coalesce(max(viewed_at),0) AS t FROM watch_play"))["t"]
    rows = []
    async for r in plex.history(since=last):
        if r.get("ratingKey") and r.get("viewedAt"):
            rows.append((str(r["ratingKey"]), str(r["grandparentRatingKey"]) if r.get("grandparentRatingKey") else None,
                         int(r.get("accountID") or 0), int(r["viewedAt"])))
    for row in rows:
        await db.execute_nocommit("INSERT OR IGNORE INTO watch_play (plex_key, show_key, account_id, viewed_at) VALUES (?,?,?,?)", row)
    await db.commit()
    if job and rows:
        await job.log("plex", f"Read {len(rows)} new plays from Plex's watch history")
    return len(rows)


async def summary() -> dict[str, dict]:
    """plex key (movie or series) → {"plays", "viewers", "last"} over every account."""
    out: dict[str, dict] = {}
    for r in await db.fetchall("SELECT coalesce(show_key, plex_key) AS k, count(*) AS plays, count(DISTINCT account_id) AS viewers, "
                               "max(viewed_at) AS last FROM watch_play GROUP BY k"):
        out[r["k"]] = {"plays": r["plays"], "viewers": r["viewers"],
                       "last": datetime.fromtimestamp(r["last"], timezone.utc)}
    return out
