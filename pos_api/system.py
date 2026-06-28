"""System / read-only endpoints (Phase 1). Each route just calls the existing logic in
`personal_os_ui` (imported as `core`) and returns a dict — FastAPI serializes it to JSON. The
frontend is the same single-page app, served from core.HTML (full extraction to a static file is
deferred to the cutover phase to avoid divergence while both apps run).
"""
import os
from datetime import date, datetime

from fastapi import APIRouter
from fastapi.responses import FileResponse

import personal_os_ui as core

router = APIRouter()

TRACKS = ("korean", "se", "dsa", "career", "review")
_INDEX_HTML = os.path.join(os.path.dirname(__file__), "static", "index.html")


@router.get("/")
def index():
    # Single-page app, served from the extracted static file (no longer embedded in the .py).
    return FileResponse(_INDEX_HTML, media_type="text/html; charset=utf-8")


@router.get("/anki_status")
def anki_status() -> dict:
    return {"running": core.anki_running(), "build": core.build_info()}


@router.get("/sessions")
def sessions() -> dict:
    out = {}
    for t in TRACKS:
        s = core.load_session(t)
        if s:
            out[t] = s
    return out


@router.get("/progress")
def progress() -> dict:
    return {"progress": core.load_progress(), "summary": core.progress_summary()}


@router.get("/history")
def history():
    return core.daily_history()


@router.get("/dsa_roadmap")
def dsa_roadmap() -> dict:
    return {"roadmap": core.dsa_roadmap(), "solutions": core.list_solutions()}


@router.get("/solutions")
def solutions() -> dict:
    return {"solutions": core.list_solutions()}


@router.get("/solution/{slug}")
def solution(slug: str) -> dict:
    return {"slug": slug, "code": core.read_solution(slug)}


@router.get("/overview")
def overview() -> dict:
    result = {}
    psum = core.progress_summary()
    prog_data = core.load_progress()
    for t in TRACKS:
        session = core.load_session(t)
        lesson_text = core.read_active_lesson(t)
        lesson_title = ""
        if lesson_text:
            for line in lesson_text.splitlines():
                line = line.strip()
                if line.startswith("#"):
                    lesson_title = line.lstrip("#").strip()
                    break
            if not lesson_title:
                lesson_title = "Active lesson"
        result[t] = {
            "has_session": session is not None,
            "exchanges": len(session["msgs"]) // 2 if session else 0,
            "saved": session.get("saved", "") if session else "",
            "has_lesson": bool(lesson_text),
            "lesson_title": lesson_title,
            "progress": psum.get(t, {}),
            "due": sum(1 for i in prog_data.get(t, {}).get("items", []) if core.is_due(i)),
        }
    try:
        # Optional goal-date countdown shown on the dashboard. Set your own target (or None to disable).
        goal_date = os.environ.get("POS_GOAL_DATE")  # e.g. "2026-12-31"
        target = datetime.strptime(goal_date, "%Y-%m-%d").date() if goal_date else None
        days_to_target = (target - date.today()).days if target else None
    except Exception:
        days_to_target = None
    meta = {
        "anki": core.anki_review_stats(),
        "days_to_target": days_to_target,
        "review_due": len(core.review_agenda()),
        "applications": core.applications_summary(),
        "plan": core.todays_plan(),
        "korean_lesson": core.current_korean_lesson()[1],  # for the "Next lesson" confirm
    }
    return {"tracks": result, "meta": meta}
