"""Live events for the UI (Server-Sent Events) and the activity log.

Everything Curatarr does or asks another program to do is written to the activity
log and pushed to every open browser, so nothing happens out of sight.
"""
import asyncio
import json

from . import db

_subscribers: set[asyncio.Queue] = set()


def subscribe() -> asyncio.Queue:
    q: asyncio.Queue = asyncio.Queue(maxsize=500)
    _subscribers.add(q)
    return q


def unsubscribe(q: asyncio.Queue):
    _subscribers.discard(q)


def publish(event: str, data: dict):
    message = {"event": event, "data": data}
    for q in list(_subscribers):
        try:
            q.put_nowait(message)
        except asyncio.QueueFull:
            # A stalled browser tab must not block the app; it reconnects and refetches.
            _subscribers.discard(q)


async def _redact(text: str | None) -> str | None:
    """Never let a saved API key or token reach the log, even inside an error message or URL."""
    if not text:
        return text
    for row in await db.fetchall("SELECT api_key FROM connection WHERE length(api_key) >= 4"):
        text = text.replace(row["api_key"], "•••")
    return text


async def log(source: str, message: str, *, level="info", item_id=None, job_id=None, detail=None):
    message = await _redact(message)
    from . import logs
    logs.write("info" if level == "success" else level, source, message, item_id=item_id, detail=detail,
               job=(job_id, None) if job_id and not logs.current_job.get() else None)
    detail_json = await _redact(json.dumps(detail)) if detail is not None else None
    if detail is not None:
        detail = json.loads(detail_json)
    row_id = await db.execute(
        "INSERT INTO activity(level, source, item_id, job_id, message, detail) VALUES (?,?,?,?,?,?)",
        (level, source, item_id, job_id, message, detail_json))
    row = await db.fetchone("SELECT * FROM activity WHERE id=?", (row_id,))
    row["detail"] = detail
    publish("activity", row)
    return row_id


def item_changed(item_id: int | None, kind: str | None = None):
    publish("item", {"id": item_id, "kind": kind})


def library_changed():
    publish("library", {})


def connections_changed():
    publish("connections", {})
