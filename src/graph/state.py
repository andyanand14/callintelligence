"""Pipeline data contracts (SPEC §5).

This is a leaf module: it imports only pydantic and the standard library, so every
layer can depend on it without cycles. Models are added by milestone (SPEC §5):
`AudioInput` and `AudioProperties` at M1, the rest at M2.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class AudioProperties(BaseModel):
    """Duration, sample rate, channels and format of a validated audio file."""

    model_config = ConfigDict(frozen=True)

    duration_seconds: float = Field(ge=0)
    sample_rate: int = Field(gt=0)
    channels: int = Field(gt=0)
    format: Literal["wav", "mp3", "flac", "m4a"]


class AudioInput(BaseModel):
    """An uploaded call recording plus optional caller metadata."""

    audio_data: bytes
    filename: str
    caller_id: str | None = None
    department: str | None = None
    timestamp: datetime | None = None
