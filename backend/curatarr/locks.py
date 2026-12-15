"""One answer to "may this file be replaced?": never when it's locked as final.

A title you approved and locked as final is done. Nothing Curatarr starts may swap its file: no
better-release proposal, no grab (from Fixes or the Replace tab), no replacement of a damaged
file, no size reduction, and no season pack that would bring along a locked episode. Unlock it first.
(Radarr/Sonarr don't upgrade it either: locking unmonitors it there.)
"""
from __future__ import annotations

from . import db


async def is_locked(item_id: int) -> bool:
    return bool(await db.fetchone("SELECT 1 FROM final_lock WHERE item_id=?", (item_id,)))


async def locked_set() -> set[int]:
    return {r["item_id"] for r in await db.fetchall("SELECT item_id FROM final_lock")}


async def locked_episodes(show_id: int, season: int | None = None) -> list[str]:
    sql = ("SELECT e.season, e.episode FROM item e JOIN final_lock fl ON fl.item_id=e.id "
           "WHERE e.parent_id=? AND e.kind='episode'" + (" AND e.season=?" if season is not None else "") + " ORDER BY e.season, e.episode")
    rows = await db.fetchall(sql, (show_id, season) if season is not None else (show_id,))
    return [f"S{(r['season'] or 0):02d}E{(r['episode'] or 0):02d}" for r in rows]


async def guard(item_id: int, season_pack: int | None = None):
    """Raise ValueError when the file (or, for a season pack, any episode of that season) is locked."""
    it = await db.fetchone("SELECT id, kind, parent_id, season FROM item WHERE id=?", (item_id,))
    if not it:
        return
    if season_pack is not None:
        show = it["parent_id"] if it["kind"] == "episode" else it["id"]
        eps = await locked_episodes(show, season_pack)
        if eps:
            raise ValueError(f"Season {season_pack} has episodes locked as final ({', '.join(eps[:6])}"
                             f"{' …' if len(eps) > 6 else ''}); a season pack would replace them. Unlock them first.")
        return
    if it["kind"] == "show":
        if await locked_episodes(it["id"]):
            raise ValueError("Episodes of this series are locked as final. Unlock them first.")
    elif await is_locked(item_id):
        raise ValueError("Locked as final, so its file isn't replaced. Unlock it first.")
