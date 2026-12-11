"""Live sources of change: Plex's notification websocket and the periodic full sync."""
import asyncio
import json
import logging
from urllib.parse import urlencode

import websockets

from . import db, events, jobs, library

log = logging.getLogger("curatarr.live")

PLEX_PROCESSED = 5
PLEX_DELETED = 9


async def plex_listener():
    """Follow Plex library changes so the UI updates without a refresh."""
    pending: dict[str, asyncio.Task] = {}
    connected_for = None
    while True:
        conn = await library.plex_connection()
        if not conn:
            await asyncio.sleep(15)
            continue
        base = conn["url"].rstrip("/").replace("https://", "wss://").replace("http://", "ws://")
        url = f"{base}/:/websockets/notifications?{urlencode({'X-Plex-Token': conn['api_key']})}"
        try:
            async with websockets.connect(url, open_timeout=10, ping_interval=30, max_size=2**22) as ws:
                if connected_for != conn["id"]:
                    await events.log("plex", f"Listening for live changes from {conn['name']}")
                    connected_for = conn["id"]
                async for raw in ws:
                    try:
                        msg = json.loads(raw).get("NotificationContainer", {})
                    except ValueError:
                        continue
                    if msg.get("type") != "timeline":
                        continue
                    for entry in msg.get("TimelineEntry", []):
                        key, state = str(entry.get("itemID")), entry.get("state")
                        if entry.get("type") not in (1, 2, 4):   # movie, show, episode
                            continue
                        if state == PLEX_PROCESSED:
                            _debounce(pending, key, library.refresh_plex_item(key))
                        elif state == PLEX_DELETED:
                            _debounce(pending, key, library.remove_plex_item(key))
                    # Settings may have changed the Plex server.
                    current = await library.plex_connection()
                    if not current or current["id"] != conn["id"] or current["url"] != conn["url"]:
                        break
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            if connected_for is not None:
                await events.log("plex", f"Lost the live connection to Plex ({exc}); retrying", level="warning")
            connected_for = None
            await asyncio.sleep(20)


def _debounce(pending, key, coro, delay=3.0):
    old = pending.get(key)
    if old and not old.done():
        old.cancel()

    async def later():
        try:
            await asyncio.sleep(delay)
            await coro
        except asyncio.CancelledError:
            coro.close()
            raise
        except Exception as exc:  # noqa: BLE001
            await events.log("plex", f"Could not refresh item {key}: {exc}", level="error")
    pending[key] = asyncio.create_task(later())


async def scheduler():
    """Run a full sync on startup (once Plex is configured) and then on the configured interval."""
    await asyncio.sleep(5)
    # Linking is one cheap request per Radarr/Sonarr, so refresh it on every start.
    if await library.connections("radarr") or await library.connections("sonarr"):
        await jobs.start("link", "Link Radarr/Sonarr", library.link_job)
    # Finish a first read that was interrupted (e.g. by an update), or find the path mapping.
    # Only files never read before are touched.
    # Files marked unreachable are retried too: they may predate a path mapping. Only their
    # paths are checked, so this costs nothing once everything is reachable.
    pending = await db.fetchone("SELECT 1 FROM media_file WHERE probe_status IS NULL OR probe_status='missing' LIMIT 1")
    no_mapping = not await db.get_setting("path_mappings")
    if pending or (no_mapping and await db.fetchone("SELECT 1 FROM media_file LIMIT 1")):
        from . import scanner
        await jobs.start("scan", "File scan", lambda job: scanner.scan(job, retry_missing=True))
    while True:
        hours = max(float(await db.get_setting("sync_interval_hours") or 6), 0.25)
        last = await db.fetchone("SELECT (julianday('now') - julianday(max(started_at))) * 24 AS age "
                                 "FROM job WHERE kind='sync'")
        age = last["age"] if last and last["age"] is not None else None
        if age is not None and age < hours:
            await asyncio.sleep(min((hours - age) * 3600, 600))
            continue
        if await library.plex_connection():
            await jobs.start("sync", "Library sync", library.full_sync)
        await asyncio.sleep(600)
