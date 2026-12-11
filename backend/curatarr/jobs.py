"""Background jobs with live progress and cancellation."""
import asyncio
import time

from . import db, events

_tasks: dict[int, asyncio.Task] = {}
_running_kinds: dict[str, int] = {}


class Job:
    def __init__(self, job_id: int, kind: str):
        self.id = job_id
        self.kind = kind
        self.total = None
        self.done = 0
        self._last_push = 0.0

    async def _push(self, force=False):
        now = time.monotonic()
        if not force and now - self._last_push < 0.5:
            return
        self._last_push = now
        row = await db.fetchone("SELECT * FROM job WHERE id=?", (self.id,))
        events.publish("job", row)

    async def set_total(self, total):
        self.total = total
        await db.execute("UPDATE job SET total=? WHERE id=?", (total, self.id))
        await self._push(force=True)

    async def advance(self, n=1, message=None):
        self.done += n
        progress = (self.done / self.total) if self.total else 0
        await db.execute("UPDATE job SET done=?, progress=?, message=coalesce(?, message) WHERE id=?",
                         (self.done, min(progress, 1.0), message, self.id))
        await self._push()

    async def message(self, text):
        await db.execute("UPDATE job SET message=? WHERE id=?", (text, self.id))
        await self._push(force=True)

    async def log(self, source, message, **kw):
        await events.log(source, message, job_id=self.id, **kw)


def running(kind: str) -> int | None:
    return _running_kinds.get(kind)


async def start(kind: str, title: str, fn, *, item_id=None, exclusive=True) -> int:
    """Start fn(job) in the background. With exclusive=True only one job of this kind runs."""
    if exclusive and kind in _running_kinds:
        return _running_kinds[kind]
    job_id = await db.execute("INSERT INTO job(kind, title, status, item_id) VALUES (?,?, 'running', ?)",
                              (kind, title, item_id))
    await db.execute("UPDATE job SET started_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?", (job_id,))
    job = Job(job_id, kind)
    if exclusive:
        _running_kinds[kind] = job_id

    async def runner():
        status, msg = "done", None
        try:
            result = await fn(job)
            msg = result if isinstance(result, str) else None
        except asyncio.CancelledError:
            status, msg = "cancelled", "Cancelled"
        except Exception as exc:  # noqa: BLE001 - surfaced to the user, not swallowed
            status, msg = "failed", f"{type(exc).__name__}: {exc}"
            await events.log("curatarr", f"{title} failed: {exc}", level="error", job_id=job_id)
        finally:
            _tasks.pop(job_id, None)
            if _running_kinds.get(kind) == job_id:
                _running_kinds.pop(kind, None)
        await db.execute(
            "UPDATE job SET status=?, message=coalesce(?, message), progress=CASE WHEN ?='done' THEN 1 ELSE progress END, "
            "finished_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?", (status, msg, status, job_id))
        await job._push(force=True)

    _tasks[job_id] = asyncio.create_task(runner())
    await job._push(force=True)
    return job_id


def cancel(job_id: int) -> bool:
    task = _tasks.get(job_id)
    if task:
        task.cancel()
        return True
    return False
