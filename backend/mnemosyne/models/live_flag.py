"""A live transcript line marked "Not said" while recording (services/live_flags.py)."""

from datetime import datetime

from pydantic import Field

from .base import ApiModel


class LiveFlag(ApiModel):
    id: str
    source: str  # the live source kind: "mic" or "system"
    start: float  # seconds into the part's recording, as the live_segment event had them
    end: float
    text: str
    part: int = 0  # the recording (part) the line was heard in
    created_at: datetime = Field(default_factory=datetime.now)


class LiveFlagCreate(ApiModel):
    source: str
    start: float
    end: float
    text: str = ""
    # Which part the line is in; left out, the part being recorded now.
    part: int | None = None


class LiveEdit(ApiModel):
    """A live line whose text was corrected while recording (services/live_flags.py): the
    corrections carry into the final transcript where it heard the same words."""

    id: str
    source: str
    start: float  # as LiveFlag: seconds into the part's recording
    end: float
    part: int = 0
    heard: str  # the line as the live transcript had it
    text: str  # as it was corrected
    created_at: datetime = Field(default_factory=datetime.now)


class LiveEditSet(ApiModel):
    source: str
    start: float
    end: float
    heard: str
    text: str
    part: int | None = None  # left out: the part being recorded now
