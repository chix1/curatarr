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
    from . import automations
    await automations.setup()
    await events.log("curatarr", f"Curatarr {__version__} started")
    from . import player
    tasks = [asyncio.create_task(live.plex_listener()), asyncio.create_task(live.scheduler()), player.start_watchdog()]
    yield
    for t in tasks:
        t.cancel()
    await db.close()


app = FastAPI(title="Curatarr", version=__version__, lifespan=lifespan)
app.include_router(router)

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
