"""Pattern scoring: standardized logistic regression with catalog priors
(plan §1.4, R4, R6, F10).

``score = σ(b + Σ wᵢ · zᵢ)`` with ``zᵢ = clip((xᵢ − μᵢ) / σᵢ, ±5)`` using the
hand-set priors in :mod:`sentinel.patterns.catalog` (**uncalibrated**). An
approved site calibration changes this:

* ``platt`` — ``σ(scale · logit + bias)`` (bias + global scale only);
* ``full`` — ``σ(scale · (bias + Σ w'ᵢ · zᵢ))`` with refit weights ``w'``
  (missing weights fall back to the prior).

Threshold = pattern base threshold + sensitivity offset, clipped to
[0.05, 0.95]. Contributing signals are the top-3 ``|wᵢ zᵢ|`` terms, sent as
names + coarse levels (low < 1 ≤ medium < 2 ≤ high), never raw numbers.

:class:`EventGate` turns per-frame scores into events: a pattern fires when its
score stays ≥ threshold for ≥ ``persistence_ms`` of capture time; then a
per-camera, per-pattern cooldown applies (escalation to a higher stage always
bypasses it) and shadow events are capped per camera-hour.
"""

from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Callable

from sentinel.patterns.catalog import (
    FEATURE_ALLOWLIST,
    PATTERNS,
    SENSITIVITY_OFFSET,
    STAGE_RANK,
    PatternSpec,
)
from sentinel.patterns.settings import CalibrationParams

Z_CLIP = 5.0
SIGNAL_COUNT = 3


@dataclass(frozen=True)
class Signal:
    name: str
    level: str


@dataclass(frozen=True)
class ScoreResult:
    pattern: str
    score: float
    threshold: float
    signals: tuple[Signal, ...]
    calibrated: bool
    features: dict[str, float] = field(default_factory=dict)
    mean_override: dict[str, float] | None = None

    @property
    def over(self) -> bool:
        return self.score >= self.threshold


def threshold_for(spec: PatternSpec, sensitivity: str) -> float:
    offset = SENSITIVITY_OFFSET.get(sensitivity, 0.0)
    return float(min(0.95, max(0.05, spec.base_threshold + offset)))


def _sigmoid(x: float) -> float:
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    e = math.exp(x)
    return e / (1.0 + e)


def _level(contribution: float) -> str:
    c = abs(contribution)
    return "low" if c < 1.0 else "medium" if c < 2.0 else "high"


def score_pattern(
    pattern: str,
    features: dict[str, float],
    *,
    sensitivity: str = "standard",
    calibration: CalibrationParams | None = None,
    mean_override: dict[str, float] | None = None,
) -> ScoreResult:
    """Score one feature vector. Raises ``ValueError`` on non-allowlisted keys."""
    spec = PATTERNS[pattern]
    for key in features:
        if key not in FEATURE_ALLOWLIST:
            raise ValueError(f"feature {key!r} is not allowlisted")
    missing = [k for k in spec.priors if k not in features]
    if missing:
        raise ValueError(f"missing features for {pattern}: {missing}")
    weights = {k: p.weight for k, p in spec.priors.items()}
    bias = spec.bias
    if calibration is not None and calibration.kind == "full" and calibration.weights:
        weights.update({k: float(v) for k, v in calibration.weights.items() if k in weights})
        bias = calibration.bias
    contributions: dict[str, float] = {}
    for key, prior in spec.priors.items():
        mean = (mean_override or {}).get(key, prior.mean)
        z = (float(features[key]) - mean) / prior.std
        z = max(-Z_CLIP, min(Z_CLIP, z))
        contributions[key] = weights[key] * z
    logit = bias + sum(contributions.values())
    if calibration is not None:
        if calibration.kind == "full" and calibration.weights:
            logit = calibration.scale * logit
        else:
            logit = calibration.scale * logit + calibration.bias
    ranked = sorted(contributions.items(), key=lambda kv: (-abs(kv[1]), kv[0]))[:SIGNAL_COUNT]
    return ScoreResult(
        pattern=pattern,
        score=_sigmoid(logit),
        threshold=threshold_for(spec, sensitivity),
        signals=tuple(Signal(name, _level(c)) for name, c in ranked),
        calibrated=calibration is not None,
        features={k: float(v) for k, v in features.items()},
        mean_override={k: float(v) for k, v in mean_override.items()} if mean_override else None,
    )


@dataclass
class _Persist:
    since: float | None = None
    last_ts: float = -math.inf


@dataclass(frozen=True)
class FireDecision:
    fire: bool
    reason: str  # "fire" | "persisting" | "below" | "cooldown" | "shadow_cap" | "ood_abstain"
    escalation: bool = False
    e_value: float = 1.0
    log_e: float = 0.0
    threshold_log_e: float = 0.0
    e_ratio: float = 0.0
    conformal_p: float = 1.0
    epistemic_sd: float = 0.0
    aleatoric_sd: float = 0.0
    eta_eff: float = 0.0
    alpha_t: float = 0.05
    alpha_target: float = 0.05


class EventGate:
    """Persistence, cooldown (escalation bypass) and shadow cap for one camera."""

    def __init__(
        self,
        *,
        cooldown_s: float = 30.0,
        shadow_cap_per_hour: int = 60,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.cooldown_s = float(cooldown_s)
        self.shadow_cap = int(shadow_cap_per_hour)
        self._clock = clock
        self._persist: dict[tuple[str, frozenset], _Persist] = {}
        self._last_fire: dict[str, tuple[float, int]] = {}
        self._shadow: deque[float] = deque()
        self.suppressed_cooldown = 0
        self.suppressed_shadow_cap = 0

    def observe(
        self,
        result: ScoreResult,
        *,
        group: frozenset,
        capture_ts: float,
        stage: str,
        shadow: bool,
        max_gap_s: float,
    ) -> FireDecision:
        spec = PATTERNS[result.pattern]
        key = (result.pattern, group)
        state = self._persist.setdefault(key, _Persist())
        if not result.over:
            state.since = None
            state.last_ts = capture_ts
            return FireDecision(False, "below")
        if state.since is None or capture_ts - state.last_ts > max_gap_s:
            state.since = capture_ts
        state.last_ts = capture_ts
        if (capture_ts - state.since) * 1000.0 < spec.persistence_ms:
            return FireDecision(False, "persisting")
        now = self._clock()
        rank = STAGE_RANK[stage]
        last = self._last_fire.get(result.pattern)
        escalation = last is not None and rank > last[1] and now - last[0] < self.cooldown_s
        if last is not None and now - last[0] < self.cooldown_s and not escalation:
            self.suppressed_cooldown += 1
            return FireDecision(False, "cooldown")
        if shadow:
            while self._shadow and now - self._shadow[0] > 3600.0:
                self._shadow.popleft()
            if len(self._shadow) >= self.shadow_cap:
                self.suppressed_shadow_cap += 1
                return FireDecision(False, "shadow_cap")
            self._shadow.append(now)
        self._last_fire[result.pattern] = (now, rank)
        state.since = None
        return FireDecision(True, "fire", escalation)

    def prune(self, live_groups: set[tuple[str, frozenset]]) -> None:
        for key in [k for k in self._persist if k not in live_groups]:
            del self._persist[key]

    def _apply_cooldown_and_shadow_cap(self, pattern: str, stage: str, shadow: bool) -> tuple[bool, str, bool]:
        now = self._clock()
        rank = STAGE_RANK[stage]
        last = self._last_fire.get(pattern)
        escalation = last is not None and rank > last[1] and now - last[0] < self.cooldown_s
        if last is not None and now - last[0] < self.cooldown_s and not escalation:
            self.suppressed_cooldown += 1
            return False, "cooldown", False
        if shadow:
            while self._shadow and now - self._shadow[0] > 3600.0:
                self._shadow.popleft()
            if len(self._shadow) >= self.shadow_cap:
                self.suppressed_shadow_cap += 1
                return False, "shadow_cap", False
            self._shadow.append(now)
        self._last_fire[pattern] = (now, rank)
        return True, "fire", escalation


class SequentialRiskGate(EventGate):
    """Anytime-valid continuous-time log-supermartingale e-process + adaptive conformal gate (E2).

    Replaces step-reset ``persistence_ms`` accumulation with Laplace/kinematic probit
    attenuation, online regime-stratified Adaptive Conformal Inference, optional ORT-CUDA
    ``ENetSession`` tilt-centered density ratios, and reflected log-supermartingale
    wealth ``l_t = max(0, l_{t-1} + log e_t)`` firing at ``l_t >= log(1 / alpha_t)``,
    while sharing cooldown (escalation bypass) and shadow hourly caps with :class:`EventGate`.
    """

    def __init__(
        self,
        *,
        cooldown_s: float = 30.0,
        shadow_cap_per_hour: int = 60,
        clock: Callable[[], float] = time.monotonic,
        alpha_target: float = 0.05,
        tau_ood: float = 1.25,
        require_cuda: bool = False,
        enet_session: Any | None = None,
    ) -> None:
        super().__init__(cooldown_s=cooldown_s, shadow_cap_per_hour=shadow_cap_per_hour, clock=clock)
        from sentinel.risk.conformal import CudaUncertaintyProjector, RegimeAdaptiveConformal  # noqa: PLC0415
        from sentinel.risk.eprocess import ContinuousTimeEProcess, EProcessConfig  # noqa: PLC0415

        self.alpha_target = float(alpha_target)
        self.tau_ood = float(tau_ood)
        self.projector = CudaUncertaintyProjector(require_cuda=require_cuda, tau_ood=tau_ood)
        self.eprocess = ContinuousTimeEProcess(EProcessConfig(alpha_target=alpha_target))
        self.conformal: dict[str, RegimeAdaptiveConformal] = {
            p: RegimeAdaptiveConformal(alpha_target=alpha_target, tau_ood=tau_ood) for p in PATTERNS
        }
        self.enet_session = enet_session
        self.risk_metadata: dict[str, dict[str, Any]] = {}
        self._stgcn_null_residuals: dict[str, deque[float]] = {p: deque(maxlen=256) for p in PATTERNS}
        self._last_stgcn_null_forecast: dict[str, Any] = {}

    def configure_pattern_risk(
        self,
        pattern: str,
        *,
        hessian_inv: Mapping[str, Any] | None = None,
        conformal_q: Mapping[str, Any] | None = None,
        eprocess_cfg: Mapping[str, Any] | None = None,
    ) -> None:
        if pattern not in PATTERNS:
            raise ValueError(f"unknown pattern {pattern!r}")
        self.risk_metadata[pattern] = {
            "hessian_inv": hessian_inv,
            "conformal_q": conformal_q,
            "eprocess_cfg": eprocess_cfg,
        }

    def max_log_e(self) -> float:
        return self.eprocess.max_log_e()

    def observe(  # type: ignore[override]
        self,
        result: ScoreResult,
        *,
        group: frozenset,
        capture_ts: float,
        stage: str,
        shadow: bool,
        max_gap_s: float,
        calibration: CalibrationParams | None = None,
        observation: Any | None = None,
        regime: str = "low_crowd:day",
        mean_override: Mapping[str, float] | None = None,
        stgcn_forecast: Any | None = None,
    ) -> FireDecision:
        from sentinel.risk.eprocess import (  # noqa: PLC0415
            standardize_allowlist_window,
            stgcn_pattern_tilted_evalue,
        )

        meta = self.risk_metadata.get(result.pattern) or {}
        hessian_inv = meta.get("hessian_inv")
        eff_mean_override = mean_override if mean_override is not None else result.mean_override
        unc = self.projector.evaluate(
            result.pattern,
            result.features,
            calibration=calibration,
            hessian_inv=hessian_inv,
            observation=observation,
            mean_override=eff_mean_override,
        )
        aci_engine = self.conformal[result.pattern]
        aci = aci_engine.observe(
            unc.eta_eff,
            regime=regime,
            sigma_epi=unc.sigma_epi,
            is_null_sample=not result.over,
        )
        key = (result.pattern, group)
        window = self.eprocess.push_features(key, result.features)

        if unc.ood_abstain or aci.abstained_ood:
            cur_log_e = self.eprocess.state_log_e(key)
            thresh_l = math.log(1.0 / max(1e-4, aci.alpha_t))
            return FireDecision(
                False,
                "ood_abstain",
                e_value=math.exp(min(cur_log_e, 60.0)),
                log_e=cur_log_e,
                threshold_log_e=thresh_l,
                e_ratio=min(1.0, cur_log_e / max(thresh_l, 1e-9)),
                conformal_p=aci.p_conf,
                epistemic_sd=unc.sigma_epi,
                aleatoric_sd=unc.sigma_ale,
                eta_eff=unc.eta_eff,
                alpha_t=aci.alpha_t,
                alpha_target=aci_engine.alpha_target,
            )

        cfg_p0 = (meta.get("eprocess_cfg") or {}).get("p0")
        fallback_p0 = float(cfg_p0) if isinstance(cfg_p0, (int, float)) else (0.22 * result.threshold)
        p0 = min(
            0.55 * result.threshold,
            max(0.05, aci_engine.null_baseline_prob(regime, fallback_p0=fallback_p0)),
        )

        enet_e: float | None = None
        if self.enet_session is not None:
            seq_fp16 = standardize_allowlist_window(window)
            enet_vals = self.enet_session.infer_tilted_evalues(seq_fp16[None, :, :], pattern=result.pattern)
            enet_e = float(enet_vals[0])

        stgcn_null_buf = self._stgcn_null_residuals.setdefault(result.pattern, deque(maxlen=256))
        cfg_stgcn_log_z = (meta.get("eprocess_cfg") or {}).get("stgcn_null_mgf_log_z")
        manifest_sg_log_z = (
            float(cfg_stgcn_log_z)
            if (
                not isinstance(cfg_stgcn_log_z, bool)
                and isinstance(cfg_stgcn_log_z, (int, float))
                and math.isfinite(float(cfg_stgcn_log_z))
            )
            else None
        )
        stgcn_e, stgcn_raw_delta = stgcn_pattern_tilted_evalue(
            result.pattern,
            stgcn_forecast,
            null_residuals=stgcn_null_buf,
            manifest_log_z=manifest_sg_log_z,
        )

        step = self.eprocess.observe(
            key,
            unc.prob_attenuated,
            capture_ts=capture_ts,
            max_gap_s=max_gap_s,
            alpha_t=aci.alpha_t,
            p0=p0,
            enet_tilted_e=enet_e,
            stgcn_tilted_e=stgcn_e,
        )
        # Strictly F_{s-1}-measurable null calibration: update buffer only AFTER step e-value evaluation,
        # and deduplicate per distinct PrecursorForecast instance so repeated camera-level frames/groups
        # never collapse Empirical-Bernstein variance with identical copies.
        if (
            stgcn_raw_delta is not None
            and not result.over
            and stgcn_forecast is not None
            and stgcn_forecast is not self._last_stgcn_null_forecast.get(result.pattern)
        ):
            stgcn_null_buf.append(stgcn_raw_delta)
            self._last_stgcn_null_forecast[result.pattern] = stgcn_forecast

        if not (step.fired and result.over):
            reason = "persisting" if (result.over or step.log_e > 0.0) else "below"
            return FireDecision(
                False,
                reason,
                e_value=step.e_value,
                log_e=step.log_e,
                threshold_log_e=step.threshold_log_e,
                e_ratio=step.e_ratio,
                conformal_p=aci.p_conf,
                epistemic_sd=unc.sigma_epi,
                aleatoric_sd=unc.sigma_ale,
                eta_eff=unc.eta_eff,
                alpha_t=aci.alpha_t,
                alpha_target=aci_engine.alpha_target,
            )

        ok, gate_reason, escalation = self._apply_cooldown_and_shadow_cap(result.pattern, stage, shadow)
        self.eprocess.reset_key(key)
        return FireDecision(
            ok,
            gate_reason,
            escalation=escalation,
            e_value=step.e_value,
            log_e=step.log_e,
            threshold_log_e=step.threshold_log_e,
            e_ratio=step.e_ratio,
            conformal_p=aci.p_conf,
            epistemic_sd=unc.sigma_epi,
            aleatoric_sd=unc.sigma_ale,
            eta_eff=unc.eta_eff,
            alpha_t=aci.alpha_t,
            alpha_target=aci_engine.alpha_target,
        )

    def prune(self, live_groups: set[tuple[str, frozenset]]) -> None:
        super().prune(live_groups)
        self.eprocess.prune(live_groups)
