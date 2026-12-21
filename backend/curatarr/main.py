"""Curatarr – one container that curates a Plex library for long-term storage."""
import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import __version__, db, events, live
from .api import router

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
STATIC = Path(os.environ.get("CURATARR_STATIC", Path(__file__).resolve().parents[2] / "frontend" / "dist"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.connect()
    from . import logs
    logs.install()
    from . import automations
    await automations.setup()
    await events.log("curatarr", f"Curatarr {__version__} started")
    from . import player
    tasks = [asyncio.create_task(live.plex_listener()), asyncio.create_task(live.scheduler()), player.start_watchdog(),
             asyncio.create_task(catch_up())]
    yield
    for t in tasks:
        t.cancel()
    await db.close()


async def catch_up():
    """Notifications sent while Curatarr was down are lost (Radarr, Sonarr, Muxarr and qbit_manage
    don't send them again), so a minute after starting, Curatarr asks each program for what it
    would have heard: Muxarr's finished and failed conversions, the hard links, and whether
    replacements of damaged files have been imported."""
    from . import damaged, goal, jobs, library, muxarr, scanner
    await asyncio.sleep(5)
    if not await db.fetchone("SELECT 1 FROM goal_state LIMIT 1") and await db.fetchone("SELECT 1 FROM media_file LIMIT 1"):
        await jobs.start("goals", "Work out where every title stands", goal.fill_in)
    await asyncio.sleep(55)
    try:
        if await library.connections("muxarr"):
            await jobs.start("muxarr-pickup", "Catch up on Muxarr after a restart", muxarr.pick_up_processed, exclusive=False)
        await jobs.start("hardlinks", "Check hard links after a restart", scanner.recheck_hardlinks, exclusive=False)
        n = await damaged.check_grabbed()
        await damaged.put_back_pending()
        if n:
            await events.log("curatarr", f"{n} damaged file{'s were' if n != 1 else ' was'} replaced while Curatarr was down", level="success")
    except Exception as e:  # noqa: BLE001
        await events.log("curatarr", f"Catching up after the restart failed: {e}", level="warning")


app = FastAPI(title="Curatarr", version=__version__, lifespan=lifespan)
app.include_router(router)


@app.middleware("http")
async def _fresh_inbox(request, call_next):
    """Anything that changes something (a button, a webhook) makes the Fixes list re-gather."""
    response = await call_next(request)
    if request.method != "GET":
        from . import inbox
        inbox.invalidate()
    return response

if (STATIC / "assets").exists():
    app.mount("/assets", StaticFiles(directory=STATIC / "assets"), name="assets")


@app.get("/{path:path}", include_in_schema=False)
async def spa(path: str):
    if path.startswith("api/"):
        return JSONResponse({"detail": "Not found"}, status_code=404)
    candidate = STATIC / path
    if path and candidate.is_file() and STATIC in candidate.resolve().parents:
        return FileResponse(candidate)
    index = STATIC / "index.html"
    if index.exists():
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
    return JSONResponse({"detail": "Frontend not built"}, status_code=503)
