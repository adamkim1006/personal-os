"""Personal OS — FastAPI app (Phases 0-4).

Runs PARALLEL to the legacy stdlib server (personal_os_ui.py on :7337) during migration; this app
defaults to :7338. It reuses every logic function from personal_os_ui (imported as `core`) and only
replaces the transport layer.

Run:  cd ~/Desktop/personal-os-app && ~/Desktop/.pos-venv/bin/uvicorn pos_api.app:app --port 7338 --reload
"""
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

import personal_os_ui as core
from . import session, system


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Phase 4: one-time data upgrade on startup — same call the legacy main() makes.
    try:
        core.migrate_progress()
    except Exception as e:
        core._log(f"lifespan migrate_progress failed: {type(e).__name__}: {e}")
    try:
        core.prewarm_claude()  # boot a Claude process now so the first turn is warm too
    except Exception as e:
        core._log(f"lifespan prewarm failed: {type(e).__name__}: {e}")
    yield
    try:
        core.shutdown_claude_pool()  # don't leave an idle Claude process behind
    except Exception:
        pass


app = FastAPI(title="Personal OS API", version="2.0", lifespan=lifespan)


@app.middleware("http")
async def log_errors(request: Request, call_next):
    """Phase 4: centralized error handling — any unhandled exception is logged (90-Sessions/error.log)
    instead of vanishing, and the client gets a clean 500. (Errors that happen mid-stream are handled
    inside the generator, as before.)"""
    try:
        return await call_next(request)
    except Exception as e:
        core._log(f"API {request.method} {request.url.path}: {type(e).__name__}: {e}")
        return JSONResponse({"error": "internal error"}, status_code=500)


# Phase 4: modular routers instead of one big request handler.
app.include_router(system.router)
app.include_router(session.router)
