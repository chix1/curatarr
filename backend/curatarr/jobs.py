"""Background jobs with live progress. Every job can be paused, resumed and stopped.

A job pauses or stops at its next checkpoint (between files or items), so a file that is
being written is always finished cleanly first.
"""
import asyncio
import traceback
import time

from . import db, events

_tasks: dict[int, asyncio.Task] = {}
_jobs: dict[int, "Job"] = {}
_running_kinds: dict[str, int] = {}


class Stopped(Exception):
    """Raised at a checkpoint when the user stopped the job."""


class Job:
    def __init__(self, job_id: int, kind: str):
        self.id = job_id
        self.kind = kind
        self.total = None
        self.done = 0
        self._last_push = 0.0
        self._resume = asyncio.Event()
        self._resume.set()
        self.stop_requested = False
        self.title = None
        self._step = None            # (text, started) of the current step, for the log

    async def _push(self, force=False):
        now = time.monotonic()
        if not force and now - self._last_push < 0.5:
            return
        self._last_push = now
        row = await db.fetchone("SELECT * FROM job WHERE id=?", (self.id,))
        events.publish("job", row)

    async def checkpoint(self):
        """Call between units of work. Waits while paused; raises Stopped when stopped."""
        if self.stop_requested:
            raise Stopped()
        if not self._resume.is_set():
            await self._resume.wait()
            if self.stop_requested:
                raise Stopped()

    @property
    def paused(self):
        return not self._resume.is_set()

    async def set_total(self, total):
        self.total = total
        await db.execute("UPDATE job SET total=? WHERE id=?", (total, self.id))
        await self._push(force=True)

    async def advance(self, n=1, message=None):
        if message:
            self._log_step(message)
        self.done += n
        progress = (self.done / self.total) if self.total else 0
        await db.execute("UPDATE job SET done=?, progress=?, message=coalesce(?, message) WHERE id=?",
                         (self.done, min(progress, 1.0), message, self.id))
        await self._push()
        await self.checkpoint()

    def _log_step(self, text):
        """Each progress message starts a step; the log gets how long the previous one took."""
        from . import logs
        now = time.monotonic()
        if self._step:
            ms = int((now - self._step[1]) * 1000)
            logs.write("debug" if ms < 2000 else "info", "job", f"Step: {self._step[0]}", duration_ms=ms)
        self._step = (text, now)

    async def set_progress(self, fraction: float, message: str | None = None, step: bool = False):
        """Progress within a long step (0–1) and what it's doing now. step=True starts a new logged step;
        otherwise the text only updates what's shown (an encode's percentage, say)."""
        if message and step:
            self._log_step(message)
        await db.execute("UPDATE job SET progress=?, message=coalesce(?, message) WHERE id=?",
                         (max(0.0, min(float(fraction), 1.0)), message, self.id))
        await self._push()

    async def message(self, text):
        self._log_step(text)
        await db.execute("UPDATE job SET message=? WHERE id=?", (text, self.id))
        await self._push(force=True)

    async def log(self, source, message, **kw):
        await events.log(source, message, job_id=self.id, **kw)


def running(kind: str) -> int | None:
    return _running_kinds.get(kind)


async def start(kind: str, title: str, fn, *, item_id=None, exclusive=True, automation_id=None) -> int:
    """Start fn(job) in the background. With exclusive=True only one job of this kind runs."""
    if exclusive and kind in _running_kinds:
        return _running_kinds[kind]
    job_id = await db.execute("INSERT INTO job(kind, title, status, item_id, automation_id, started_at) "
                              "VALUES (?,?, 'running', ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ','now'))",
                              (kind, title, item_id, automation_id))
    job = Job(job_id, kind)
    job.title = title
    _jobs[job_id] = job
    if exclusive:
        _running_kinds[kind] = job_id

    async def runner():
        from . import logs
        logs.current_job.set((job_id, title))
        started = time.monotonic()
        logs.write("info", "job", f"Job started: {title}" + (f" (automation {automation_id})" if automation_id else ""), item_id=item_id)
        status, msg = "done", None
        try:
            result = await fn(job)
            msg = result if isinstance(result, str) else None
        except (Stopped, asyncio.CancelledError):
            status, msg = "cancelled", f"Stopped after {job.done}" + (f" of {job.total}" if job.total else "")
            await events.log("curatarr", f"{title} stopped", level="warning", job_id=job_id)
        except Exception as exc:  # noqa: BLE001 - surfaced to the user, not swallowed
            status, msg = "failed", f"{type(exc).__name__}: {exc}"
            logs.write("error", "job", f"{title} failed: {exc}", detail={"traceback": traceback.format_exc()[-8000:]})
            await events.log("curatarr", f"{title} failed: {exc}", level="error", job_id=job_id)
        finally:
            _tasks.pop(job_id, None)
            _jobs.pop(job_id, None)
            if _running_kinds.get(kind) == job_id:
                _running_kinds.pop(kind, None)
        job._log_step(None)
        ms = int((time.monotonic() - started) * 1000)
        logs.write("error" if status == "failed" else "warning" if status == "cancelled" else "info", "job",
                   f"Job {status}: {title}" + (f" – {msg}" if msg else ""), duration_ms=ms, item_id=item_id,
                   detail={"done": job.done, "total": job.total})
        await db.execute(
            "UPDATE job SET status=?, message=coalesce(?, message), progress=CASE WHEN ?='done' THEN 1 ELSE progress END, "
            "finished_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?", (status, msg, status, job_id))
        from . import inbox
        inbox.invalidate()
        await job._push(force=True)

    _tasks[job_id] = asyncio.create_task(runner())
    await job._push(force=True)
    return job_id


async def pause(job_id: int) -> bool:
    job = _jobs.get(job_id)
    if not job or job.paused:
        return False
    job._resume.clear()
    await db.execute("UPDATE job SET status='paused' WHERE id=?", (job_id,))
    await events.log("curatarr", "Job paused – it stops at the next file", job_id=job_id)
    await job._push(force=True)
    return True


async def resume(job_id: int) -> bool:
    job = _jobs.get(job_id)
    if not job or not job.paused:
        return False
    await db.execute("UPDATE job SET status='running' WHERE id=?", (job_id,))
    job._resume.set()
    await events.log("curatarr", "Job resumed", job_id=job_id)
    await job._push(force=True)
    return True


async def stop(job_id: int) -> bool:
    """Stop at the next checkpoint. A job that never checkpoints is cancelled outright."""
    job = _jobs.get(job_id)
    if not job:
        return False
    job.stop_requested = True
    job._resume.set()
    task = _tasks.get(job_id)

    async def hard_stop():
        await asyncio.sleep(30)
        if task and not task.done():
            task.cancel()
    asyncio.create_task(hard_stop())
    return True


async def pause_all():
    return [j for j in list(_jobs) if await pause(j)]


async def resume_all():
    return [j for j in list(_jobs) if await resume(j)]
