# Personal OS — FastAPI migration (parallel)

The FastAPI app **is** the Personal OS as of the 2026-06-19 cutover — it serves on **:7337** (the
daily port). It imports `personal_os_ui` as a library (`core`) and reuses all of its logic; only
routing/streaming is reimplemented. The frontend lives in `static/index.html` (extracted from the
old embedded Python string). The legacy stdlib server is retired — its original form is preserved
in `~/Desktop/personal_os_ui.legacy_backup.py`.

## Run
```
cd ~/Desktop
.pos-venv/bin/uvicorn pos_api.app:app --port 7337            # daily
.pos-venv/bin/uvicorn pos_api.app:app --port 7337 --reload   # active dev (auto-restart on save)
```
`--reload` auto-restarts on file save (this removes the "stale server" problem from the legacy app).
Interactive API docs at http://localhost:7338/docs.

## Layout
- `app.py` — FastAPI app: lifespan (`migrate_progress` on startup), error-logging middleware, routers.
- `system.py` — read endpoints: `/`, `/anki_status`, `/sessions`, `/overview`, `/progress`, `/history`.
- `session.py` — mutations + streaming: `/stream` (SSE), `/save_session`, `/new_session`, `/clear_lesson`.
- `models.py` — Pydantic request models (validation).

## Migration status
- [x] Phase 0 — scaffold, venv, import core as a library
- [x] Phase 1 — read endpoints + serve UI (from `core.HTML`)
- [x] Phase 2 — write endpoints + Pydantic validation
- [x] Phase 3 — SSE streaming via `StreamingResponse` over the existing generator (sync fn → threadpool,
      so the event loop isn't blocked; concurrent requests work during a tutor turn)
- [x] Phase 4 — error-logging middleware, modular routers, lifespan startup
- [x] Phase 5 — cutover: now on :7337; `core.HTML` extracted to `static/index.html`; legacy server
      retired (preserved in `personal_os_ui.legacy_backup.py`); `deploy-personal-os` skill updated
- [ ] Phase 6 — (optional) JSON state → SQLite + ORM
- [ ] Follow-ups: fix/remove the build-stamp staleness badge (watches the old file); optional
      fully-async `claude` subprocess; delete `Handler`/`main` remnants from the legacy backup if unwanted

## Notes
- The tutor subprocess isolation flags live in `core.stream_response` and carry over unchanged.
- Data still lives in `90-Sessions/*.json` via `core.save_json` (atomic). SQLite is Phase 6.
- A fully-async `claude` subprocess (vs the current threadpool'd sync generator) is an optional
  Phase 3 refinement; not required for concurrency.
