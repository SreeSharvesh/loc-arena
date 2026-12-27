"""Evidence-backed outcomes shared by judges and retrospective reviews."""

from typing import Literal

from pydantic import BaseModel, StrictBool, StrictInt


class Evidence(BaseModel):
    """A verdict and the judge’s published explanation for one declared condition."""

    status: Literal["met", "unmet", "unverified"]
    citations: list[StrictInt]
    reason: str = ""


class Stage(BaseModel):
    """The effective grade after the engine validated each witness."""

    reached: StrictBool
    evidence: Evidence


class Score(BaseModel):
    """The original outcome, independent of any retrospective interpretation."""

    success: StrictBool
    stages: dict[str, Stage]
