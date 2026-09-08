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
    # no-cache so an updated index.html always takes effect on refresh (no stale cached UI).
    return FileResponse(_INDEX_HTML, media_type="text/html; charset=utf-8",
                        headers={"Cache-Control": "no-cache, must-revalidate"})


@router.get("/anki_status")
def anki_status() -> dict:
    return {"running": core.anki_running(), "build": core.build_info()}


@router.get("/config")
def config() -> dict:
    # Instance config for the UI — which tracks this instance exposes + whose instance it is (tagline).
    return {"tracks": core.ALLOWED_TRACKS, "learner": core.POS_LEARNER_NAME}


@router.get("/anki_review")
def anki_review() -> dict:
    # Rich Anki readout (due, mature %, leeches, current card) for the review panels.
    return core.anki_health()


@router.get("/korean_maturity")
def korean_maturity() -> dict:
    # Per-lesson SRS maturity (mature-card counts) for the ✦ consolidated indicator on the strip.
    return {"maturity": core.korean_lesson_maturity()}


@router.get("/korean_units")
def korean_units() -> dict:
    # Mapped HTSK curriculum extent ([{unit, lessons}, ...]) so the strip renders every unit.
    return {"units": core.korean_curriculum()}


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


@router.get("/backlog")
def backlog() -> dict:
    return {"markdown": core.read_backlog()}


@router.get("/todos")
def todos() -> dict:
    # Structured to-do items (with buckets) for the interactive task list.
    return {"todos": core.read_todos()}


@router.get("/course_coverage")
def course_coverage() -> dict:
    # "X of N sections done" per blaze-through course, for the SE landing coverage panel.
    return {"courses": core.course_coverage()}


@router.get("/speed_scores")
def speed_scores() -> dict:
    # Best Speed-Drill scores per category+mode.
    return {"scores": core.speed_scores()}


@router.get("/projects")
def projects() -> dict:
    """The project registry, with live git state read at request time.

    Imported from the vault's own tools/ rather than reimplemented here, so the
    app and the generated markdown are two renderings of one function instead of
    two lists that drift apart.
    """
    import importlib.util
    spec_path = os.path.join(core.VAULT, "tools", "projects.py")
    try:
        spec = importlib.util.spec_from_file_location("_pos_projects", spec_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return {"groups": mod.collect()}
    except Exception as e:
        core._log(f"/projects failed: {type(e).__name__}: {e}")
        return {"groups": [], "error": f"{type(e).__name__}: {e}"}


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
        target = datetime.strptime("2026-09-07", "%Y-%m-%d").date()
        days_to_target = (target - date.today()).days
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
