"""Pydantic request models (Phase 2). FastAPI validates/coerces incoming JSON against these and
returns a 422 automatically if the body is malformed — replacing the old hand-parsed `body.get(...)`.
"""
from typing import Any, List, Optional
from pydantic import BaseModel, Field, field_validator

TRACKS = {"korean", "se", "dsa", "career", "review"}


class TrackReq(BaseModel):
    track: str

    @field_validator("track")
    @classmethod
    def _known_track(cls, v: str) -> str:
        if v not in TRACKS:
            raise ValueError(f"unknown track: {v!r} (expected one of {sorted(TRACKS)})")
        return v


class SaveSessionReq(TrackReq):
    msgs: List[Any] = Field(default_factory=list)


class StreamReq(BaseModel):
    messages: List[Any] = Field(default_factory=list)
    track: str = ""
    fresh: bool = False
    code: str = ""          # DSA: live code-editor contents (tutor visibility)
    code_output: str = ""   # DSA: last run output


class CaptureReq(BaseModel):
    text: str


class EaseReq(BaseModel):
    ease: int = 3


class ExplainCardReq(BaseModel):
    front: str = ""
    back: str = ""


class TodoAddReq(BaseModel):
    text: str
    due: str = ""


class TodoToggleReq(BaseModel):
    id: str
    done: bool = True


class TodoIdReq(BaseModel):
    id: str


class TodoEditReq(BaseModel):
    id: str
    text: str = ""
    due: str = ""


class CourseToggleReq(BaseModel):
    course: str
    section: str


class SpeedScoreReq(BaseModel):
    category: str
    mode: str = "blitz"
    score: int = 0


class RunCodeReq(BaseModel):
    code: str
    stdin: str = ""


class RunTestsReq(BaseModel):
    code: str
    entry: str
    cases: List[Any] = Field(default_factory=list)
    compare: str = "exact"


class SaveSolutionReq(BaseModel):
    entry: str = ""
    title: str = ""
    code: str
    topic: str = ""
    seconds: int = 0
    passed: int = 0
    total: int = 0
