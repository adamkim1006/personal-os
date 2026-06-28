"""Session / mutation + streaming endpoints (Phases 2 & 3).

Phase 2: bodies are validated by the Pydantic models in models.py.
Phase 3: /stream returns a StreamingResponse over the EXISTING sync generator core.stream_response.
Because these path functions are sync (`def`), Starlette runs them — and iterates the streaming
generator — in a threadpool, so the long-running `claude` subprocess no longer blocks the event
loop. That alone fixes the old single-threaded limitation (other requests, e.g. the /anki_status
poll, are served concurrently during a tutor turn). A fully-async subprocess is a later refinement,
not required for that win.
"""
from fastapi import APIRouter
from fastapi.responses import StreamingResponse

import personal_os_ui as core
from .models import RunCodeReq, RunTestsReq, SaveSessionReq, SaveSolutionReq, StreamReq, TrackReq

router = APIRouter()


@router.post("/save_solution")
def save_solution(req: SaveSolutionReq) -> dict:
    # DSA — archive a solution to the vault (shows on the roadmap; reviewable/re-solvable).
    return core.save_solution(req.entry, req.title, req.code, topic=req.topic,
                              seconds=req.seconds, passed=req.passed, total=req.total)


@router.post("/run_code")
def run_code(req: RunCodeReq) -> dict:
    # DSA code editor — execute the user's Python (server-side, timed) and return stdout/stderr.
    return core.run_python(req.code, stdin=req.stdin)


@router.post("/run_tests")
def run_tests(req: RunTestsReq) -> dict:
    # DSA — run the user's code against the tutor-defined LeetCode-style cases.
    return core.run_tests(req.code, req.entry, req.cases, compare=req.compare)


@router.post("/stream")
def stream(req: StreamReq):
    gen = core.stream_response(req.messages, req.track, fresh=req.fresh,
                               code=req.code, code_output=req.code_output)
    return StreamingResponse(
        gen,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/save_session")
def save_session(req: SaveSessionReq) -> dict:
    ok = core.save_session(req.track, req.msgs) if req.msgs else False
    return {"ok": ok}


@router.post("/new_session")
def new_session(req: TrackReq) -> dict:
    core.archive_session(req.track)
    core.clear_active_lesson(req.track)
    return {"ok": True}


@router.post("/clear_lesson")
def clear_lesson(req: TrackReq) -> dict:
    core.clear_active_lesson(req.track)
    # "New lesson" on Korean advances to the next HTSK lesson (same behavior as the old handler).
    advanced = core.advance_korean_lesson() if req.track == "korean" else None
    return {"ok": True, "lesson": advanced}
