"""Per-camera face-capture gate (design §1, v3 §A).

Inference produces no head crops for a camera whose gate is not open; the faces
service and the worker re-check before matching. Every closed state returns a
specific ``reason_code``, a one-line ``reason_text``, and an ``unlock_hint`` saying
what opens it.

Residential-private cameras: design §1 lists ``residential_private`` as an audience
but never as a matching audience. A private home's camera sees household members,
guests, and passers-by who have not consented, so the gate treats it as closed for
live 1:N everywhere. The owner unlocks it by reclassifying the camera as
``consented_population`` once every enrolled person has given a written release
(the same evidence bar as the consented tier).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

from sentinel.compliance.jurisdictions import (
    BASIS_INCIDENT,
    RULES_BY_KEY,
    RULES_VERSION,
    EffectiveRules,
    resolve_rules,
)

ONBOARDING_NOT_STARTED = "not_started"
ONBOARDING_AWAITING_CONFIRMATION = "awaiting_confirmation"
ONBOARDING_ACTIVE = "active"
ONBOARDING_STATES = frozenset(
    {ONBOARDING_NOT_STARTED, ONBOARDING_AWAITING_CONFIRMATION, ONBOARDING_ACTIVE}
)

AUDIENCE_PUBLIC_FACING = "public_facing"
AUDIENCE_EMPLOYEE_ONLY = "employee_only"
AUDIENCE_CONSENTED_POPULATION = "consented_population"
AUDIENCE_RESIDENTIAL_PRIVATE = "residential_private"
AUDIENCES = frozenset(
    {
        AUDIENCE_PUBLIC_FACING,
        AUDIENCE_EMPLOYEE_ONLY,
        AUDIENCE_CONSENTED_POPULATION,
        AUDIENCE_RESIDENTIAL_PRIVATE,
    }
)

SITE_TYPES = frozenset(
    {"retail", "office", "k12_school", "residential", "venue", "other"}
)

# Reason codes, in evaluation order.
R_KILL_SWITCH = "kill_switch"
R_CAMERA_DISABLED = "camera_disabled"
R_ONBOARDING_NOT_STARTED = "onboarding_not_started"
R_AWAITING_CONFIRMATION = "awaiting_confirmation"
R_POLICY_NOT_ACKNOWLEDGED = "policy_not_acknowledged"
R_POLICY_CHANGED = "policy_changed"
R_JURISDICTION_INCOMPLETE = "jurisdiction_incomplete"
R_JURISDICTION_UNSUPPORTED = "jurisdiction_unsupported"
R_INVALID_AUDIENCE = "invalid_audience"
R_JURISDICTION_DISABLED = "jurisdiction_disabled"
R_PUBLIC_FACING_BLOCKED = "public_facing_blocked"
R_RESIDENTIAL_PRIVATE = "residential_private"
R_CONSENTED_TIER_AUDIENCE = "consented_tier_audience"
R_MISSING_ATTESTATIONS = "missing_attestations"
R_OPEN = "open"

ATTESTATION_LABELS = {
    "dpia_uploaded": "DPIA upload",
    "appropriate_policy_document": "appropriate policy document",
    "mhmda_attestation": "My Health My Data Act attestation",
    "substantial_public_interest": "substantial-public-interest condition",
    "security_purpose_only": "security-purpose-only attestation",
    "comprehensive_law_opt_in_consent": "state privacy law opt-in consent attestation",
}


@dataclass(frozen=True)
class CameraGateInput:
    """Everything the gate needs about one camera, its site, and its tenant."""

    face_recognition_enabled: bool
    #: Value of config ``faces.enabled``. ``False`` means the kill switch is engaged.
    faces_enabled: bool
    onboarding_state: str
    acknowledged_policy_hash: str | None
    current_policy_hash: str
    country: str | None
    region: str | None
    city: str | None
    site_type: str | None
    audience: str
    attestations: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True)
class PolicyDecisionStep:
    """One ordered policy-evaluation step recorded in ``GateDecision.decision_trace``."""

    check: str
    passed: bool
    reason_code: str | None = None
    detail: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "check": self.check,
            "passed": self.passed,
            "reason_code": self.reason_code,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class GateDecision:
    open: bool
    reason_code: str
    reason_text: str
    unlock_hint: str
    live_matching_allowed: bool
    watchlist_allowed: bool
    unknown_logging_allowed: bool
    jurisdiction_keys: tuple[str, ...] = ()
    decision_trace: tuple[PolicyDecisionStep, ...] = ()
    rules_version: str = RULES_VERSION
    matched_rule_keys: tuple[str, ...] = ()
    evaluated_at: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "open": self.open,
            "reason_code": self.reason_code,
            "reason_text": self.reason_text,
            "unlock_hint": self.unlock_hint,
            "live_matching_allowed": self.live_matching_allowed,
            "watchlist_allowed": self.watchlist_allowed,
            "unknown_logging_allowed": self.unknown_logging_allowed,
            "jurisdiction_keys": list(self.jurisdiction_keys),
            "matched_rule_keys": list(self.matched_rule_keys),
            "rules_version": self.rules_version,
            "evaluated_at": self.evaluated_at,
            "decision_trace": [step.to_dict() for step in self.decision_trace],
        }


def _evaluated_at_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _closed(
    code: str,
    text: str,
    hint: str,
    rules: EffectiveRules | None = None,
    *,
    trace: list[PolicyDecisionStep] | None = None,
    evaluated_at: str | None = None,
) -> GateDecision:
    rule_keys = rules.rule_keys if rules else ()
    return GateDecision(
        open=False,
        reason_code=code,
        reason_text=text,
        unlock_hint=hint,
        live_matching_allowed=False,
        watchlist_allowed=False,
        unknown_logging_allowed=False,
        jurisdiction_keys=rule_keys,
        decision_trace=tuple(trace or ()),
        rules_version=rules.rules_version if rules else RULES_VERSION,
        matched_rule_keys=rule_keys,
        evaluated_at=evaluated_at or _evaluated_at_iso(),
    )


def _label(rules: EffectiveRules, source: str) -> tuple[str, str]:
    key = rules.sources.get(source)
    if key is None:
        return ("this jurisdiction", "local law")
    rule = RULES_BY_KEY[key]
    return (rule.display_name, rule.short_cite)


def evaluate_camera_gate(inp: CameraGateInput) -> GateDecision:
    """Decide whether face capture (and live 1:N matching) is allowed for a camera."""
    evaluated_at = _evaluated_at_iso()
    trace: list[PolicyDecisionStep] = []

    if not inp.faces_enabled:
        text = "Off: face recognition kill switch is engaged (faces.enabled=false)"
        trace.append(PolicyDecisionStep("master_enabled", False, R_KILL_SWITCH, text))
        return _closed(
            R_KILL_SWITCH,
            text,
            "Set faces.enabled=true in the configuration.",
            trace=trace,
            evaluated_at=evaluated_at,
        )
    trace.append(PolicyDecisionStep("master_enabled", True, None, "faces.enabled=true"))

    if not inp.face_recognition_enabled:
        text = "Off: face recognition is turned off for this camera"
        trace.append(PolicyDecisionStep("camera_enabled", False, R_CAMERA_DISABLED, text))
        return _closed(
            R_CAMERA_DISABLED,
            text,
            "An owner turns on face recognition for this camera (dual control if 2+ owners).",
            trace=trace,
            evaluated_at=evaluated_at,
        )
    trace.append(
        PolicyDecisionStep("camera_enabled", True, None, "camera.face_recognition_enabled=true")
    )

    if inp.onboarding_state == ONBOARDING_AWAITING_CONFIRMATION:
        text = "Waiting: upgraded install awaiting owner confirmation of face recognition onboarding"
        trace.append(
            PolicyDecisionStep("onboarding_state", False, R_AWAITING_CONFIRMATION, text)
        )
        return _closed(
            R_AWAITING_CONFIRMATION,
            text,
            "The owner completes onboarding: confirm site location and acknowledge the notice kit.",
            trace=trace,
            evaluated_at=evaluated_at,
        )
    if inp.onboarding_state != ONBOARDING_ACTIVE:
        text = "Waiting: face recognition onboarding has not been completed"
        trace.append(
            PolicyDecisionStep("onboarding_state", False, R_ONBOARDING_NOT_STARTED, text)
        )
        return _closed(
            R_ONBOARDING_NOT_STARTED,
            text,
            "The owner completes the ~60 s onboarding: site location, camera audiences, notice kit.",
            trace=trace,
            evaluated_at=evaluated_at,
        )
    trace.append(
        PolicyDecisionStep("onboarding_state", True, None, f"onboarding_state={inp.onboarding_state}")
    )

    if not inp.acknowledged_policy_hash:
        text = "Waiting: the biometric policy and notice kit have not been acknowledged"
        trace.append(
            PolicyDecisionStep("policy_acknowledged", False, R_POLICY_NOT_ACKNOWLEDGED, text)
        )
        return _closed(
            R_POLICY_NOT_ACKNOWLEDGED,
            text,
            "The owner reviews and acknowledges the current biometric policy.",
            trace=trace,
            evaluated_at=evaluated_at,
        )
    trace.append(
        PolicyDecisionStep("policy_acknowledged", True, None, "biometric policy acknowledged")
    )

    if inp.acknowledged_policy_hash != inp.current_policy_hash:
        text = "Waiting: the biometric policy text changed since it was acknowledged"
        trace.append(PolicyDecisionStep("policy_hash_match", False, R_POLICY_CHANGED, text))
        return _closed(
            R_POLICY_CHANGED,
            text,
            "The owner re-acknowledges the updated biometric policy.",
            trace=trace,
            evaluated_at=evaluated_at,
        )
    trace.append(
        PolicyDecisionStep(
            "policy_hash_match", True, None, "acknowledged policy hash matches current policy"
        )
    )

    country = (inp.country or "").strip()
    if not country:
        text = "Waiting: site location is not set"
        trace.append(
            PolicyDecisionStep("site_country_set", False, R_JURISDICTION_INCOMPLETE, text)
        )
        return _closed(
            R_JURISDICTION_INCOMPLETE,
            text,
            "Set the site's country, state, and city in site settings.",
            trace=trace,
            evaluated_at=evaluated_at,
        )
    rules = resolve_rules(country, inp.region, inp.city, inp.site_type)
    trace.append(PolicyDecisionStep("site_country_set", True, None, f"country={rules.country}"))

    if rules.country == "US" and not rules.region:
        text = "Waiting: site state is not set (US sites need a state)"
        trace.append(
            PolicyDecisionStep("site_region_set", False, R_JURISDICTION_INCOMPLETE, text)
        )
        return _closed(
            R_JURISDICTION_INCOMPLETE,
            text,
            "Set the site's state and city in site settings.",
            rules,
            trace=trace,
            evaluated_at=evaluated_at,
        )
    trace.append(
        PolicyDecisionStep("site_region_set", True, None, f"region={rules.region or 'n/a'}")
    )

    if not rules.supported:
        text = f"Blocked: no face recognition rules for country {rules.country}"
        trace.append(
            PolicyDecisionStep("jurisdiction_supported", False, R_JURISDICTION_UNSUPPORTED, text)
        )
        return _closed(
            R_JURISDICTION_UNSUPPORTED,
            text,
            "Not available for this country yet; contact support if the location is wrong.",
            rules,
            trace=trace,
            evaluated_at=evaluated_at,
        )
    trace.append(
        PolicyDecisionStep(
            "jurisdiction_supported",
            True,
            None,
            f"matched_rules={','.join(rules.rule_keys)}",
        )
    )

    if inp.audience not in AUDIENCES:
        text = "Waiting: camera audience is not classified"
        trace.append(PolicyDecisionStep("camera_audience_valid", False, R_INVALID_AUDIENCE, text))
        return _closed(
            R_INVALID_AUDIENCE,
            text,
            "Classify the camera audience in camera settings.",
            rules,
            trace=trace,
            evaluated_at=evaluated_at,
        )
    trace.append(
        PolicyDecisionStep("camera_audience_valid", True, None, f"audience={inp.audience}")
    )

    if rules.disabled:
        name, cite = _label(rules, "disabled")
        text = f"Blocked: live 1:N face matching is disabled in {name} — {cite}"
        trace.append(
            PolicyDecisionStep("jurisdiction_enabled", False, R_JURISDICTION_DISABLED, text)
        )
        return _closed(
            R_JURISDICTION_DISABLED,
            text,
            "Not unlockable at this site; live matching is unavailable here.",
            rules,
            trace=trace,
            evaluated_at=evaluated_at,
        )
    trace.append(PolicyDecisionStep("jurisdiction_enabled", True, None, f"tier={rules.tier}"))

    if inp.audience == AUDIENCE_PUBLIC_FACING and rules.public_facing_blocked:
        name, cite = _label(rules, "public_block")
        if rules.consented_population_only:
            hint = (
                "Only cameras covering a consented population (every enrolled person "
                "signed a written release) can be enabled; reclassify if accurate."
            )
        else:
            hint = (
                "Public-facing cameras cannot be enabled here; employee-only or "
                "consented-population cameras can."
            )
        text = f"Blocked: {name} public-facing camera — {cite}"
        trace.append(
            PolicyDecisionStep("public_facing_allowed", False, R_PUBLIC_FACING_BLOCKED, text)
        )
        return _closed(
            R_PUBLIC_FACING_BLOCKED,
            text,
            hint,
            rules,
            trace=trace,
            evaluated_at=evaluated_at,
        )
    trace.append(
        PolicyDecisionStep(
            "public_facing_allowed",
            True,
            None,
            f"audience={inp.audience}, public_facing_blocked={rules.public_facing_blocked}",
        )
    )

    if inp.audience == AUDIENCE_RESIDENTIAL_PRIVATE:
        text = "Blocked: live 1:N matching is off for residential-private cameras"
        trace.append(
            PolicyDecisionStep("residential_private_allowed", False, R_RESIDENTIAL_PRIVATE, text)
        )
        return _closed(
            R_RESIDENTIAL_PRIVATE,
            text,
            "Reclassify as consented_population once every enrolled person has signed "
            "a written release.",
            rules,
            trace=trace,
            evaluated_at=evaluated_at,
        )
    trace.append(
        PolicyDecisionStep(
            "residential_private_allowed", True, None, "audience is not residential_private"
        )
    )

    if (
        rules.consented_population_only
        and inp.audience != AUDIENCE_CONSENTED_POPULATION
    ):
        name, cite = _label(rules, "consent")
        text = f"Blocked: {name} allows matching only on consented-population cameras — {cite}"
        trace.append(
            PolicyDecisionStep("consented_tier_audience", False, R_CONSENTED_TIER_AUDIENCE, text)
        )
        return _closed(
            R_CONSENTED_TIER_AUDIENCE,
            text,
            "Reclassify the camera as consented_population if every enrolled person seen "
            "by it has signed a written release.",
            rules,
            trace=trace,
            evaluated_at=evaluated_at,
        )
    trace.append(
        PolicyDecisionStep(
            "consented_tier_audience",
            True,
            None,
            f"consented_population_only={rules.consented_population_only}",
        )
    )

    present = frozenset(inp.attestations)
    missing = sorted(rules.required_attestations - present)
    if missing:
        names = ", ".join(ATTESTATION_LABELS.get(a, a) for a in missing)
        first = rules.sources.get(f"attest:{missing[0]}")
        where = RULES_BY_KEY[first].display_name if first else "this jurisdiction"
        text = f"Waiting: {where} requires {names}"
        trace.append(
            PolicyDecisionStep("required_attestations", False, R_MISSING_ATTESTATIONS, text)
        )
        return _closed(
            R_MISSING_ATTESTATIONS,
            text,
            f"The owner records: {names}.",
            rules,
            trace=trace,
            evaluated_at=evaluated_at,
        )
    trace.append(
        PolicyDecisionStep(
            "required_attestations",
            True,
            None,
            f"required={len(rules.required_attestations)}, present={len(present)}",
        )
    )

    watchlist_allowed = (
        BASIS_INCIDENT in rules.allowed_bases.get("watchlist", frozenset())
        and rules.incident_requires <= present
    )
    trace.append(
        PolicyDecisionStep(
            "notice_and_basis_posture",
            True,
            None,
            (
                f"notices={len(rules.notice_requirements)}, "
                f"watchlist_allowed={watchlist_allowed}, "
                f"unknown_logging_allowed={rules.unknown_logging_allowed}"
            ),
        )
    )
    open_text = "Open: face capture and live matching allowed"
    trace.append(PolicyDecisionStep("gate_open", True, R_OPEN, open_text))
    return GateDecision(
        open=True,
        reason_code=R_OPEN,
        reason_text=open_text,
        unlock_hint="",
        live_matching_allowed=True,
        watchlist_allowed=watchlist_allowed,
        unknown_logging_allowed=rules.unknown_logging_allowed,
        jurisdiction_keys=rules.rule_keys,
        decision_trace=tuple(trace),
        rules_version=rules.rules_version,
        matched_rule_keys=rules.rule_keys,
        evaluated_at=evaluated_at,
    )
