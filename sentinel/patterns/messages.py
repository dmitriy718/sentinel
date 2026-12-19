"""Pattern event transport: inference -> alert worker on main Redis.

* Stream ``sentinel:patterns`` (approximate ``MAXLEN``), HKDF purpose key
  ``pattern-event-v1`` (never the face keys), signed with
  :func:`sentinel.utils.envelope.build_envelope`.
* The stage creates an event with ``msg_id`` and ``capture_ts``. The unsigned
  payload is published, or spooled on Redis failure, and signed only at
  publish/drain time with a fresh ``ts`` (so a spooled event is not stale).
* The worker opens it with ``max_age=MAX_AGE_SECONDS`` and
  ``replay_store=None``; idempotency is ``pattern_events.source_msg_id``
  UNIQUE (``ON CONFLICT DO NOTHING``), then XACK.
* Payloads carry **no tenant id, no box, no track id** (the worker derives
  the tenant from the camera row; ``extra="forbid"`` rejects anything else).
"""

from __future__ import annotations

import math
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from sentinel.patterns.catalog import (
    ENVELOPE_VERSION,
    FEATURE_ALLOWLIST,
    PATTERNS,
    SIGNAL_LEVELS,
)

STREAM = "sentinel:patterns"
STREAM_MAXLEN = 100_000
PURPOSE = "pattern-event-v1"
TYPE_EVENT = "pattern"
TYPE_CLIP = "pattern_clip"
ALLOWED_TYPES = frozenset({TYPE_EVENT, TYPE_CLIP})

#: Signature freshness accepted by the worker (covers reclaim after a crash
#: and a worker outage); equals the ``capture_ts`` acceptance window.
MAX_AGE_SECONDS = 900.0
#: Events older than this at persistence time are stored ``delayed=true``.
DELAYED_AFTER_SECONDS = 30.0
#: Spool entries older than this are dropped (and counted) at drain.
SPOOL_MAX_AGE_SECONDS = 900.0
SPOOL_MAX_LINES = 10_000

_MSG_ID = re.compile(r"^[0-9a-f]{32}$")


class Signal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    level: Literal["low", "medium", "high"]

    @field_validator("name")
    @classmethod
    def _allowlisted(cls, value: str) -> str:
        if value not in FEATURE_ALLOWLIST:
            raise ValueError("signal is not an allowlisted feature")
        return value


class PatternEventPayload(BaseModel):
    """The signed ``type: "pattern"`` payload (plan §6 F10)."""

    model_config = ConfigDict(extra="forbid")

    v: Literal[1] = ENVELOPE_VERSION
    msg_id: str
    camera_id: int = Field(ge=1)
    pattern: str
    stage: str
    score: float = Field(ge=0.0, le=1.0)
    threshold: float = Field(ge=0.0, le=1.0)
    calibrated: bool
    shadow: bool
    signals: list[Signal] = Field(default_factory=list, max_length=3)
    features: dict[str, float] = Field(default_factory=dict)
    group_size: int = Field(ge=1, le=500)
    effective_fps: float = Field(ge=0.0, le=120.0)
    model: str = Field(max_length=80)
    scorer_version: str = Field(max_length=40)
    capture_ts: float
    seq: int = Field(ge=0)
    dedupe_cell: int = Field(ge=0, le=15)
    e_value: float | None = Field(default=None, ge=0.0)
    conformal_p: float | None = Field(default=None, ge=0.0, le=1.0)
    epistemic_sd: float | None = Field(default=None, ge=0.0)
    window_features: list[dict[str, float]] | None = Field(default=None, max_length=8)
    chain_stages: list[str] | None = None
    compound_confidence: float | None = Field(default=None, ge=0.0, le=1.0)

    @field_validator("msg_id")
    @classmethod
    def _msg_id(cls, value: str) -> str:
        if not _MSG_ID.match(value):
            raise ValueError("msg_id must be 32 lowercase hex characters")
        return value

    @field_validator("pattern")
    @classmethod
    def _pattern(cls, value: str) -> str:
        if value not in PATTERNS:
            raise ValueError("unknown pattern")
        return value

    @field_validator("features")
    @classmethod
    def _features(cls, value: dict[str, float]) -> dict[str, float]:
        for key, number in value.items():
            if key not in FEATURE_ALLOWLIST:
                raise ValueError(f"feature {key!r} is not allowlisted")
            if not math.isfinite(float(number)):
                raise ValueError(f"feature {key!r} is not finite")
        return {k: float(v) for k, v in value.items()}

    @field_validator("window_features")
    @classmethod
    def _window_features(
        cls,
        value: list[dict[str, float]] | None,
    ) -> list[dict[str, float]] | None:
        if value is None:
            return None
        cleaned_window: list[dict[str, float]] = []
        for frame_features in value:
            if not isinstance(frame_features, dict):
                raise ValueError("window_features entries must be dicts")
            cleaned_frame: dict[str, float] = {}
            for key, number in frame_features.items():
                if key not in FEATURE_ALLOWLIST:
                    raise ValueError(f"window feature {key!r} is not allowlisted")
                if not math.isfinite(float(number)):
                    raise ValueError(f"window feature {key!r} is not finite")
                cleaned_frame[key] = float(number)
            cleaned_window.append(cleaned_frame)
        return cleaned_window

    @field_validator("chain_stages")
    @classmethod
    def _chain_stages(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        if len(value) < 2 or len(value) > 6:
            raise ValueError("chain_stages must contain between 2 and 6 stages")
        cleaned: list[str] = []
        for stage_name in value:
            if not isinstance(stage_name, str) or stage_name not in PATTERNS:
                raise ValueError(f"unknown chain stage {stage_name!r}")
            cleaned.append(stage_name)
        return cleaned

    @field_validator("compound_confidence")
    @classmethod
    def _compound_confidence(cls, value: float | None) -> float | None:
        if value is None:
            return None
        val = float(value)
        if not math.isfinite(val):
            raise ValueError("compound_confidence must be finite")
        return val

    @model_validator(mode="after")
    def _stage_matches_catalog(self) -> PatternEventPayload:
        spec = PATTERNS[self.pattern]
        allowed = {spec.stage}
        if self.pattern == "weapon_near_hand":
            # Critical only when corroborated (raised arm + proximity within 3 s).
            allowed.add("critical")
        if self.stage not in allowed:
            raise ValueError("stage does not match the catalog for this pattern")
        for signal in self.signals:
            if signal.level not in SIGNAL_LEVELS:
                raise ValueError("bad signal level")
        return self


class PatternClipPayload(BaseModel):
    """The signed ``type: "pattern_clip"`` payload: a finished clip for an event."""

    model_config = ConfigDict(extra="forbid")

    v: Literal[1] = ENVELOPE_VERSION
    msg_id: str
    event_msg_id: str
    camera_id: int = Field(ge=1)
    path: str = Field(min_length=1, max_length=500)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    duration_s: float | None = Field(default=None, ge=0.0, le=3600.0)

    @field_validator("msg_id", "event_msg_id")
    @classmethod
    def _ids(cls, value: str) -> str:
        if not _MSG_ID.match(value):
            raise ValueError("ids must be 32 lowercase hex characters")
        return value
