"""Effective per-camera Early Warning settings: the contract between the
policy resolver (server side, :mod:`sentinel.patterns.policy`) and the
inference pattern stage.

The stage never reads the database. The inference runtime reconciles settings
from the database (like the faces gate) and hands the stage one
:class:`EffectivePatternSettings` per camera. A camera with **no** settings
object is treated as off (fail closed).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sentinel.patterns.catalog import PATTERNS, WEAPON_CLASSES


@dataclass(frozen=True)
class CalibrationParams:
    """Active, approved calibration for one pattern at the camera's site."""

    calibration_id: int
    kind: str  # "platt" | "full"
    bias: float
    scale: float = 1.0
    weights: dict[str, float] | None = None  # full refit only
    hessian_diag: dict[str, Any] | None = None
    conformal_q: dict[str, Any] | None = None
    eprocess_cfg: dict[str, Any] | None = None


@dataclass(frozen=True)
class ZoneSpec:
    """A pattern exclusion or dwell zone in normalized (0–1) coordinates."""

    zone_id: int
    polygon: tuple[tuple[float, float], ...]
    kind: str  # "pattern_exclusion" | "dwell"
    patterns: frozenset[str] = frozenset()  # exclusion: patterns it suppresses (empty = all)
    dwell_s: float | None = None  # dwell zones: threshold seconds


@dataclass(frozen=True)
class EffectivePatternSettings:
    camera_id: int
    enabled: bool = False
    shadow: bool = False
    sensitivity: str = "standard"
    #: Effective per-pattern state after policy (True = scored).
    patterns: dict[str, bool] = field(default_factory=dict)
    #: Why a pattern is off when policy (not the owner) turned it off.
    disabled_reasons: dict[str, str] = field(default_factory=dict)
    #: COCO class names that count as weapon-like for this camera.
    weapon_classes: frozenset[str] = frozenset(k for k, v in WEAPON_CLASSES.items() if v)
    venue_crowd: bool = False
    calibration: dict[str, CalibrationParams] = field(default_factory=dict)
    zones: tuple[ZoneSpec, ...] = ()

    def pattern_on(self, key: str) -> bool:
        return self.enabled and bool(self.patterns.get(key, False))

    def calibrated(self, key: str) -> bool:
        return key in self.calibration

    def to_dict(self) -> dict[str, Any]:
        return {
            "camera_id": self.camera_id,
            "enabled": self.enabled,
            "shadow": self.shadow,
            "sensitivity": self.sensitivity,
            "patterns": dict(self.patterns),
            "disabled_reasons": dict(self.disabled_reasons),
            "weapon_classes": sorted(self.weapon_classes),
            "venue_crowd": self.venue_crowd,
            "calibration": {
                k: {
                    "calibration_id": c.calibration_id,
                    "kind": c.kind,
                    "bias": c.bias,
                    "scale": c.scale,
                    "weights": c.weights,
                    "hessian_diag": c.hessian_diag,
                    "conformal_q": c.conformal_q,
                    "eprocess_cfg": c.eprocess_cfg,
                }
                for k, c in self.calibration.items()
            },
            "zones": [
                {"zone_id": z.zone_id, "polygon": [list(p) for p in z.polygon], "kind": z.kind,
                 "patterns": sorted(z.patterns), "dwell_s": z.dwell_s}
                for z in self.zones
            ],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EffectivePatternSettings:
        return cls(
            camera_id=int(data["camera_id"]),
            enabled=bool(data.get("enabled", False)),
            shadow=bool(data.get("shadow", False)),
            sensitivity=str(data.get("sensitivity", "standard")),
            patterns={k: bool(v) for k, v in (data.get("patterns") or {}).items() if k in PATTERNS},
            disabled_reasons={str(k): str(v) for k, v in (data.get("disabled_reasons") or {}).items()},
            weapon_classes=frozenset(c for c in data.get("weapon_classes", []) if c in WEAPON_CLASSES),
            venue_crowd=bool(data.get("venue_crowd", False)),
            calibration={
                k: CalibrationParams(
                    int(v["calibration_id"]),
                    str(v["kind"]),
                    float(v["bias"]),
                    float(v.get("scale", 1.0)),
                    v.get("weights"),
                    hessian_diag=v.get("hessian_diag"),
                    conformal_q=v.get("conformal_q"),
                    eprocess_cfg=v.get("eprocess_cfg"),
                )
                for k, v in (data.get("calibration") or {}).items()
                if k in PATTERNS
            },
            zones=tuple(
                ZoneSpec(int(z["zone_id"]), tuple(tuple(p) for p in z["polygon"]), str(z["kind"]),
                         frozenset(z.get("patterns") or ()), z.get("dwell_s"))
                for z in data.get("zones") or ()
            ),
        )


def disabled(camera_id: int, reason: str) -> EffectivePatternSettings:
    """Fail-closed settings for a camera (everything off, with a reason)."""
    return EffectivePatternSettings(
        camera_id=camera_id,
        enabled=False,
        patterns={k: False for k in PATTERNS},
        disabled_reasons={k: reason for k in PATTERNS},
    )
