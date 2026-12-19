"""Early Warning pattern catalog: the single source of truth shared by the
inference stage, the alert worker, the API and the dashboard copy.

Every pattern is an *observable physical event*. Nothing here describes a
person's emotions, motives or identity, and nothing here may be joined to face
identity (see ``docs/superpowers/specs/2026-12-15-early-warning-implementation-plan.md``).

Scores are **uncalibrated** until a site-specific calibration is approved; the
priors below are hand-set, documented starting points, not measured accuracy.
"""

from __future__ import annotations

from dataclasses import dataclass, field

SCORER_VERSION = "priors-2026-12-19"
#: Running pose model id (name@sha256 prefix of end2end.onnx); calibrations go stale when it changes.
MODEL_ID = "rtmpose-t-body7@a6c2f6a3"
ENVELOPE_VERSION = 1

# ── stages and severities ────────────────────────────────────────────────

STAGE_EARLY_WARNING = "early_warning"
STAGE_ALERT = "alert"
STAGE_CRITICAL = "critical"
STAGE_WELFARE = "welfare"
STAGE_INFO = "info"
STAGES: tuple[str, ...] = (
    STAGE_EARLY_WARNING,
    STAGE_ALERT,
    STAGE_CRITICAL,
    STAGE_WELFARE,
    STAGE_INFO,
)

#: Stage -> notification dispatcher severity (critical/high/medium/low/info).
STAGE_SEVERITY: dict[str, str] = {
    STAGE_CRITICAL: "critical",
    STAGE_ALERT: "high",
    STAGE_WELFARE: "high",
    STAGE_EARLY_WARNING: "low",
    STAGE_INFO: "info",
}

#: Stages that skip the hourly notification budget (with a per-camera-hour cap).
BUDGET_BYPASS_STAGES = frozenset({STAGE_CRITICAL, STAGE_WELFARE})
BUDGET_BYPASS_CAP_PER_CAMERA_HOUR = 10

# ── features (the only inputs the scorer may see) ─────────────────────────

FEATURE_ALLOWLIST: frozenset[str] = frozenset(
    {
        "approach_speed",
        "min_distance",
        "wrist_peak_speed",
        "wrist_peak_accel",
        "limb_energy_asymmetry",
        "reaction_impulse",
        "alternation_count",
        "overlap_low_velocity_s",
        "hip_descent_speed",
        "post_fall_stillness_s",
        "aspect_change",
        "raised_arm",
        "object_wrist_distance",
        "group_size",
        "track_divergence",
        "dwell_s",
        "motion_zscore",
        "facing_valid",
        "pocket_tuck_ratio",
        "wrist_torso_dwell_s",
        "egress_accel",
        "follow_distance",
        "tandem_speed_corr",
        "pacing_reversals",
        "crouch_shield_ratio",
    }
)

#: Plain-language labels for contributing signals (operator copy).
SIGNAL_LABELS: dict[str, str] = {
    "approach_speed": "Fast approach",
    "min_distance": "Very close distance",
    "wrist_peak_speed": "Fast arm movement",
    "wrist_peak_accel": "Sudden arm movement",
    "limb_energy_asymmetry": "One-sided movement",
    "reaction_impulse": "Other person displaced",
    "alternation_count": "Repeated back-and-forth movement",
    "overlap_low_velocity_s": "Slow sustained contact",
    "hip_descent_speed": "Fast drop to the ground",
    "post_fall_stillness_s": "Not moving after the drop",
    "aspect_change": "Body went horizontal",
    "raised_arm": "Arm raised",
    "object_wrist_distance": "Object close to a hand",
    "group_size": "Number of people involved",
    "track_divergence": "People converging or dispersing",
    "dwell_s": "Time in zone",
    "motion_zscore": "Unusual motion for this hour",
    "facing_valid": "Facing direction usable",
    "pocket_tuck_ratio": "Hand tucked close to torso or hip",
    "wrist_torso_dwell_s": "Hand held near torso",
    "egress_accel": "Sudden departure acceleration",
    "follow_distance": "Close trailing distance",
    "tandem_speed_corr": "Matched trailing speed",
    "pacing_reversals": "Repeated direction reversals",
    "crouch_shield_ratio": "Crouched or head-shielding posture",
}

SIGNAL_LEVELS = ("low", "medium", "high")

# ── feedback ──────────────────────────────────────────────────────────────

FEEDBACK_LABELS = ("true_escalated", "true_resolved", "false_benign", "unsure")
REASON_CODES = (
    "play",
    "hug",
    "sport",
    "staff",
    "dance",
    "other",
    "person_ok",
    "assistance_given",
    "exclusion_zone_missed",
)
WELFARE_REASON_CODES = frozenset({"person_ok", "assistance_given", "exclusion_zone_missed"})

# ── weapon-like objects (COCO classes) ───────────────────────────────────

WEAPON_CLASSES: dict[str, bool] = {"knife": True, "scissors": False, "baseball bat": False}
WEAPON_CLASS_KEYS: dict[str, str] = {"knife": "knife", "scissors": "scissors", "baseball_bat": "baseball bat"}
WEAPON_DETECTOR_THRESHOLD = 0.25

SENSITIVITIES = ("low", "standard", "high")
#: Added to each pattern's base threshold.
SENSITIVITY_OFFSET: dict[str, float] = {"low": 0.10, "standard": 0.0, "high": -0.10}

# ── SOPs ──────────────────────────────────────────────────────────────────

SOP_FOOTER = "No action is taken against an individual on this alert alone."
SOP_MAX_CHARS = 2048
DEFAULT_SOPS: dict[str, str] = {
    STAGE_EARLY_WARNING: "Watch the camera live for 30–60 seconds.",
    STAGE_ALERT: "On-site staff observe the area and de-escalate if needed.",
    STAGE_CRITICAL: "After confirming on the live view, follow the site emergency procedure.",
    STAGE_WELFARE: "Check on the person. Call for medical help if they need it.",
    STAGE_INFO: "Review when convenient. No action is required.",
}

# ── patterns ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Prior:
    """Logistic-regression prior for one feature: weight on the standardized value."""

    weight: float
    mean: float
    std: float


@dataclass(frozen=True)
class PatternSpec:
    key: str
    label: str
    stage: str
    min_fps: float
    default_on: bool
    confrontation: bool
    base_threshold: float
    bias: float
    priors: dict[str, Prior] = field(default_factory=dict)
    #: Uses keypoint history (gap rule applies) or only boxes/Kalman tracks.
    keypoint_based: bool = True
    opt_in: bool = False
    notifies: bool = True
    persistence_ms: int = 300

    @property
    def max_gap_s(self) -> float:
        # One dropped frame at the minimum fps is tolerated, plus 10 % capture jitter.
        return max(0.2, 2.0 / self.min_fps) * 1.1


CONFRONTATION_PATTERNS = frozenset({"rapid_approach", "contact_impulse", "multi_person_rapid_movement"})

PATTERNS: dict[str, PatternSpec] = {
    "rapid_approach": PatternSpec(
        key="rapid_approach",
        label="Close-proximity rapid approach",
        stage=STAGE_EARLY_WARNING,
        min_fps=8,
        default_on=True,
        confrontation=True,
        base_threshold=0.70,
        bias=-2.0,
        priors={
            "approach_speed": Prior(1.6, 0.4, 0.5),
            "min_distance": Prior(-1.2, 1.5, 0.8),
            "motion_zscore": Prior(0.5, 0.0, 1.0),
        },
    ),
    "contact_impulse": PatternSpec(
        key="contact_impulse",
        label="Contact impulse (push or strike)",
        stage=STAGE_ALERT,
        min_fps=12,
        default_on=True,
        confrontation=True,
        base_threshold=0.75,
        bias=-2.5,
        priors={
            "wrist_peak_speed": Prior(1.2, 2.0, 1.5),
            "wrist_peak_accel": Prior(0.6, 20.0, 15.0),
            "reaction_impulse": Prior(1.5, 0.2, 0.4),
            "limb_energy_asymmetry": Prior(0.8, 0.3, 0.3),
            "overlap_low_velocity_s": Prior(-1.5, 0.3, 0.6),
            "min_distance": Prior(-0.8, 0.8, 0.5),
        },
    ),
    "multi_person_rapid_movement": PatternSpec(
        key="multi_person_rapid_movement",
        label="Multi-person rapid movement",
        stage=STAGE_CRITICAL,
        min_fps=12,
        default_on=True,
        confrontation=True,
        base_threshold=0.80,
        bias=-3.0,
        priors={
            "alternation_count": Prior(1.4, 1.0, 1.5),
            "wrist_peak_speed": Prior(0.9, 2.0, 1.5),
            "reaction_impulse": Prior(1.0, 0.2, 0.4),
            "group_size": Prior(0.4, 2.0, 1.0),
            "overlap_low_velocity_s": Prior(-1.5, 0.3, 0.6),
            "motion_zscore": Prior(0.7, 0.0, 1.0),
        },
        persistence_ms=1500,
    ),
    "person_down": PatternSpec(
        key="person_down",
        label="Person down — welfare check",
        stage=STAGE_WELFARE,
        min_fps=6,
        default_on=True,
        confrontation=False,
        base_threshold=0.70,
        bias=-2.5,
        priors={
            "hip_descent_speed": Prior(1.5, 0.3, 0.4),
            "post_fall_stillness_s": Prior(1.2, 1.0, 2.0),
            "aspect_change": Prior(1.0, 0.2, 0.3),
        },
    ),
    "weapon_near_hand": PatternSpec(
        key="weapon_near_hand",
        label="Knife-like object near hand",
        stage=STAGE_ALERT,
        min_fps=6,
        default_on=True,
        confrontation=False,
        base_threshold=0.65,
        bias=-1.5,
        priors={
            "object_wrist_distance": Prior(-1.8, 1.0, 0.8),
            "raised_arm": Prior(0.6, 0.2, 0.4),
        },
    ),
    "crowd_convergence": PatternSpec(
        key="crowd_convergence",
        label="Convergence/dispersal (tracked people)",
        stage=STAGE_ALERT,
        min_fps=4,
        default_on=False,
        confrontation=False,
        base_threshold=0.75,
        bias=-2.5,
        priors={
            "track_divergence": Prior(1.5, 0.0, 0.5),
            "group_size": Prior(0.6, 6.0, 3.0),
            "motion_zscore": Prior(0.8, 0.0, 1.0),
        },
        keypoint_based=False,
        opt_in=True,
    ),
    "extended_dwell": PatternSpec(
        key="extended_dwell",
        label="Extended dwell (owner zones)",
        stage=STAGE_INFO,
        min_fps=1,
        default_on=False,
        confrontation=False,
        base_threshold=0.5,
        bias=-1.0,
        priors={"dwell_s": Prior(1.0, 300.0, 300.0)},
        keypoint_based=False,
        opt_in=True,
        notifies=False,
    ),
    "concealment_egress": PatternSpec(
        key="concealment_egress",
        label="Concealment and rapid departure",
        stage=STAGE_ALERT,
        min_fps=8,
        default_on=True,
        confrontation=False,
        base_threshold=0.72,
        bias=-2.6,
        priors={
            "pocket_tuck_ratio": Prior(2.0, 0.40, 0.25),
            "wrist_torso_dwell_s": Prior(0.40, 0.80, 0.60),
            "egress_accel": Prior(2.4, 1.00, 0.70),
        },
        persistence_ms=600,
    ),
    "tailgating_bypass": PatternSpec(
        key="tailgating_bypass",
        label="Close trailing passage through entry",
        stage=STAGE_ALERT,
        min_fps=6,
        default_on=False,
        confrontation=False,
        base_threshold=0.72,
        bias=-2.2,
        priors={
            "follow_distance": Prior(-1.8, 1.25, 0.55),
            "tandem_speed_corr": Prior(1.7, 0.45, 0.30),
        },
        opt_in=True,
        persistence_ms=800,
    ),
    "evasive_shielding": PatternSpec(
        key="evasive_shielding",
        label="Repeated pacing reversals and head shielding",
        stage=STAGE_EARLY_WARNING,
        min_fps=4,
        default_on=True,
        confrontation=False,
        base_threshold=0.68,
        bias=-2.4,
        priors={
            "pacing_reversals": Prior(1.5, 1.5, 1.0),
            "crouch_shield_ratio": Prior(1.8, 0.35, 0.25),
        },
        persistence_ms=1200,
    ),
}

#: Escalation order used for "escalation bypasses cooldown" and burst priority.
STAGE_RANK: dict[str, int] = {
    STAGE_INFO: 0,
    STAGE_EARLY_WARNING: 1,
    STAGE_ALERT: 2,
    STAGE_WELFARE: 3,
    STAGE_CRITICAL: 4,
}

#: Burst priority when ``patterns.max_burst_cameras`` is saturated (lower = first).
BURST_PRIORITY: dict[str, int] = {
    "person_down": 0,
    "multi_person_rapid_movement": 1,
    "weapon_near_hand": 1,
    "contact_impulse": 2,
    "concealment_egress": 2,
    "tailgating_bypass": 2,
    "rapid_approach": 3,
    "evasive_shielding": 3,
    "crowd_convergence": 4,
    "extended_dwell": 5,
}

#: Words that must never appear in operator-facing pattern copy, trace text,
#: notifications or the Early Warning release notes.
BANNED_WORDS = (
    "thinking",
    "intent",
    "mind",
    "violent",
    "violence",
    "threat",
    "suspect",
    "attack",
    "assault",
    "aggressive",
    "aggression",
)


def severity_for(stage: str) -> str:
    return STAGE_SEVERITY[stage]


def display_label(pattern: str) -> str:
    spec = PATTERNS.get(pattern)
    return spec.label if spec else pattern


def alert_type_for(pattern: str) -> str:
    return f"pattern:{pattern}"


def is_pattern_alert_type(alert_type: str | None) -> bool:
    return bool(alert_type) and str(alert_type).startswith("pattern:")
