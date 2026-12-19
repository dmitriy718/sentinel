"""Identity matching and automatic-enrollment decisions (pure, no I/O).

Bands (panel-approved; similarity is cosine on L2-normalised SFace embeddings,
an uncalibrated score, never shown as a percentage):

* ``>= RECOGNIZED`` with identity margin ``>= MARGIN``: a candidate match.
  A track is *recognised* once 2 of its last 3 decisions agree.
* ``UNCERTAIN_FLOOR <= top-1 < RECOGNIZED`` (or margin too small): uncertain,
  so the person is neither recognised nor enrolled.
* ``< UNCERTAIN_FLOOR`` (= the novelty threshold): a new person. Only on
  consented cameras with auto-enrollment on does this start sample collection.

Automatic enrollment uses a two-tier quality gate: Tier A (sharp close-ups)
needs 2 samples and Tier B (desk/room distance) needs 3 samples, each at least
``ENROLL_SAMPLE_SPACING_S`` (0.8 s) apart, agreeing with each other (pairwise
cosine at least ``PAIRWISE_MIN`` for Tier A or ``PAIRWISE_MIN_TIER_B`` for
Tier B), collected without a box jump or overlap on the track, and not matching
a suppression template.
"""

from __future__ import annotations

import math
import time
from collections import OrderedDict, deque
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np

from sentinel.utils.vector_search import VectorMatrixIndex, l2_normalize_vec

RECOGNIZED = 0.42
MARGIN = 0.05
UNCERTAIN_FLOOR = 0.30
UNCERTAIN_HARD_ABORT = 0.36
UNCERTAIN_WINDOW_SIZE = 5
UNCERTAIN_WINDOW_ABORT_COUNT = 2
GROWTH_MIN = 0.50
GROWTH_POSE_DELTA_DEG = 8.0
MAX_SAMPLES_PER_IDENTITY = 8
SUPPRESSION_MATCH = 0.42
PAIRWISE_MIN = 0.50
PAIRWISE_MIN_TIER_B = 0.52
ENROLL_SAMPLES = 3
ENROLL_SAMPLES_FAST = 2
ENROLL_SAMPLE_SPACING_S = 0.8
# Tier A (fast 2-sample auto-enroll)
TIER_A_MIN_SCORE = 0.88
TIER_A_MIN_IOD = 36.0
TIER_A_MAX_YAW = 18.0
TIER_A_MAX_ROLL = 18.0
TIER_A_PITCH_RANGE = (0.36, 0.72)
TIER_A_MIN_SHARPNESS = 50.0
# Tier B (standard desk/room distance 3-sample auto-enroll; defaults for overrides)
AUTO_ENROLL_MIN_IOD = 24.0
AUTO_ENROLL_MAX_YAW = 24.0
AUTO_ENROLL_MAX_YAW_LIMIT = 25.0  # aligned with LIVE_MAX_YAW_DEG and API upper bound
AUTO_ENROLL_MAX_ROLL = 25.0
AUTO_ENROLL_PITCH_RANGE = (0.30, 0.80)
AUTO_ENROLL_MIN_SHARPNESS = 38.0
AUTO_ENROLL_MIN_SCORE = 0.80
PROVISIONAL_CAP = 256
PROVISIONAL_TTL_S = 120.0
NOVEL_CLUSTER_MATCH = 0.52
NOVEL_CLUSTER_TTL_S = 180.0
NOVEL_CLUSTER_MAX_PER_CAMERA = 48
STRONG_ABOVE = 0.55
ENROLL_REJECTED_KEY_PREFIX = "sentinel:faces:enroll_rejected:"


def enroll_rejected_key(enroll_key: str) -> str:
    return f"{ENROLL_REJECTED_KEY_PREFIX}{enroll_key}"


def l2n(vec: np.ndarray) -> np.ndarray:
    return l2_normalize_vec(vec)


def validated_recognized_threshold(value: float | None, default: float = RECOGNIZED) -> float:
    """Return a finite recognized threshold in ``[UNCERTAIN_FLOOR, 1.0]``."""
    fallback = default if not isinstance(default, bool) else RECOGNIZED
    try:
        fallback_f = float(fallback)
    except (TypeError, ValueError):
        fallback_f = RECOGNIZED
    if not (math.isfinite(fallback_f) and UNCERTAIN_FLOOR <= fallback_f <= 1.0):
        fallback_f = RECOGNIZED
    if value is None or isinstance(value, bool):
        return fallback_f
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return fallback_f
    if not (math.isfinite(parsed) and UNCERTAIN_FLOOR <= parsed <= 1.0):
        return fallback_f
    return parsed


def band_for(similarity: float, *, recognized_threshold: float | None = None) -> str:
    rec = validated_recognized_threshold(recognized_threshold, RECOGNIZED)
    if similarity >= max(STRONG_ABOVE, rec):
        return "strong"
    if similarity >= rec:
        return "possible"
    return "weak"


@dataclass
class Identity:
    identity_id: int
    samples: list[np.ndarray]
    sample_yaws: list[float] = field(default_factory=list)
    provisional: bool = False
    model_name: str = "sface-2021dec"
    expires_at: float | None = None

    def is_expired(self, now_ts: float | None = None) -> bool:
        if self.expires_at is None:
            return False
        eff_now = time.time() if now_ts is None else float(now_ts)
        return not (self.expires_at > eff_now)


@dataclass(frozen=True)
class MatchResult:
    identity_id: int | None
    top1: float
    top2: float
    kind: str  # "candidate" | "uncertain" | "novel"

    @property
    def margin(self) -> float:
        return self.top1 - self.top2


class Gallery:
    """One tenant's enrolled identities and suppression templates (in memory only)."""

    def __init__(
        self,
        identities: list[Identity],
        suppression: list[np.ndarray],
        version: int,
        *,
        model_name: str = "sface-2021dec",
        suppression_by_model: dict[str, list[np.ndarray]] | None = None,
        recognized_threshold: float | None = None,
    ) -> None:
        self.model_name = model_name
        self.recognized_threshold = validated_recognized_threshold(recognized_threshold, RECOGNIZED)
        # Partition identities by model_name so 128-d legacy and 512-d clean embeddings never mix
        self._by_model: dict[str, list[Identity]] = {}
        self.identities_by_model: dict[str, dict[int, Identity]] = {}
        self._all_identities: list[Identity] = list(identities)
        for ident in identities:
            self._by_model.setdefault(ident.model_name, []).append(ident)
            self.identities_by_model.setdefault(ident.model_name, {})[ident.identity_id] = ident
        # Backward-compatible flat map: prefer active model partition when an identity exists in multiple models
        flat: dict[int, Identity] = {}
        for ident in identities:
            if ident.identity_id not in flat or ident.model_name == self.model_name:
                flat[ident.identity_id] = ident
        self.identities = flat
        self.suppression = [l2n(t) for t in suppression]
        self.suppression_by_model: dict[str, list[np.ndarray]] = {
            m: [l2n(t) for t in lst]
            for m, lst in (suppression_by_model or {model_name: suppression}).items()
        }
        self.version = version
        self._match_indices: dict[tuple[str | None, int], tuple[list[int], VectorMatrixIndex]] = {}
        self._supp_indices: dict[tuple[str | None, int], VectorMatrixIndex] = {}
        self._build_vector_indices()

    def identity_for(self, identity_id: int, model_name: str | None = None) -> Identity | None:
        target = model_name or self.model_name
        by_m = self.identities_by_model.get(target)
        if by_m is not None and identity_id in by_m:
            return by_m[identity_id]
        if model_name is None:
            return self.identities.get(identity_id)
        return None

    def identities_for_model(self, model_name: str | None = None) -> dict[int, Identity]:
        target = model_name or self.model_name
        if target in self.identities_by_model:
            return self.identities_by_model[target]
        if model_name is None:
            return self.identities
        return {}

    def _build_bucket_index(
        self, candidates: list[Identity]
    ) -> dict[int, tuple[list[int], VectorMatrixIndex]]:
        by_dim_vecs: dict[int, list[np.ndarray]] = {}
        by_dim_gids: dict[int, list[int]] = {}
        by_dim_id_map: dict[int, dict[int, int]] = {}
        by_dim_id_list: dict[int, list[int]] = {}
        for ident in candidates:
            for s in ident.samples:
                vec = l2n(s)
                if vec.ndim != 1 or vec.shape[0] == 0:
                    continue
                dim = int(vec.shape[0])
                id_map = by_dim_id_map.setdefault(dim, {})
                gid = id_map.get(ident.identity_id)
                if gid is None:
                    gid = len(id_map)
                    id_map[ident.identity_id] = gid
                    by_dim_id_list.setdefault(dim, []).append(ident.identity_id)
                by_dim_vecs.setdefault(dim, []).append(vec)
                by_dim_gids.setdefault(dim, []).append(gid)
        built: dict[int, tuple[list[int], VectorMatrixIndex]] = {}
        for dim, vecs in by_dim_vecs.items():
            built[dim] = (by_dim_id_list[dim], VectorMatrixIndex(vecs, by_dim_gids[dim]))
        return built

    def _build_vector_indices(self) -> None:
        self._match_indices.clear()
        self._supp_indices.clear()
        for dim, entry in self._build_bucket_index(list(self.identities.values())).items():
            self._match_indices[(None, dim)] = entry
        for m, idents in self._by_model.items():
            for dim, entry in self._build_bucket_index(idents).items():
                self._match_indices[(m, dim)] = entry

        def _index_supp(key_model: str | None, items: list[np.ndarray]) -> None:
            by_dim: dict[int, list[np.ndarray]] = {}
            for t in items:
                if t.ndim == 1 and t.shape[0] > 0:
                    by_dim.setdefault(int(t.shape[0]), []).append(t)
            for dim, vecs in by_dim.items():
                self._supp_indices[(key_model, dim)] = VectorMatrixIndex(vecs)

        _index_supp(None, self.suppression)
        for m, lst in self.suppression_by_model.items():
            _index_supp(m, lst)

    def match(
        self,
        emb: np.ndarray,
        *,
        model_name: str | None = None,
        recognized_threshold: float | None = None,
        now_ts: float | None = None,
    ) -> MatchResult:
        emb = l2n(emb)
        dim = int(emb.shape[0]) if emb.ndim == 1 else 0
        eff_now = time.time() if now_ts is None else float(now_ts)
        target_model = model_name or self.model_name
        bucket_key: str | None = target_model if target_model in self._by_model else (None if model_name is None else target_model)
        indexed = self._match_indices.get((bucket_key, dim))
        if indexed is not None:
            id_list, vec_idx = indexed
            g_scores = vec_idx.group_max_scores(emb, len(id_list))
            scores = []
            model_map = self.identities_by_model.get(bucket_key, self.identities) if bucket_key is not None else self.identities
            for i in range(len(id_list)):
                if g_scores[i] <= -1.5:
                    continue
                ident_id = id_list[i]
                ident = model_map.get(ident_id)
                if ident is not None and ident.is_expired(eff_now):
                    continue
                scores.append((float(g_scores[i]), ident_id))
        else:
            candidates = self._by_model.get(target_model)
            if candidates is None and model_name is None:
                candidates = list(self.identities.values())
            scores = []
            for ident in candidates or ():
                if ident.is_expired(eff_now):
                    continue
                compatible = [s for s in ident.samples if s.shape == emb.shape]
                if compatible:
                    scores.append((max(float(np.dot(emb, s)) for s in compatible), ident.identity_id))
        scores.sort(reverse=True)
        top1, best = scores[0] if scores else (-1.0, None)
        top2 = scores[1][0] if len(scores) > 1 else -1.0
        eff_recognized = validated_recognized_threshold(recognized_threshold, self.recognized_threshold)
        if top1 >= eff_recognized and top1 - top2 >= MARGIN:
            return MatchResult(best, top1, top2, "candidate")
        if top1 >= UNCERTAIN_FLOOR:
            return MatchResult(None, top1, top2, "uncertain")
        return MatchResult(None, top1, top2, "novel")

    def is_suppressed(
        self,
        emb: np.ndarray,
        *,
        model_name: str | None = None,
        legacy_emb: np.ndarray | None = None,
    ) -> bool:
        emb = l2n(emb)
        dim = int(emb.shape[0]) if emb.ndim == 1 else 0
        target_model = model_name or self.model_name
        key_model: str | None = (
            target_model
            if target_model in self.suppression_by_model
            else (None if model_name is None else target_model)
        )
        idx = self._supp_indices.get((key_model, dim))
        if idx is not None:
            sc = idx.scores(emb)
            if sc is not None and len(sc) > 0 and float(np.max(sc)) >= SUPPRESSION_MATCH:
                return True
        if legacy_emb is not None:
            leg = l2n(legacy_emb)
            leg_dim = int(leg.shape[0]) if leg.ndim == 1 else 0
            for m in self.suppression_by_model:
                if m == target_model:
                    continue
                l_idx = self._supp_indices.get((m, leg_dim))
                if l_idx is not None:
                    l_sc = l_idx.scores(leg)
                    if l_sc is not None and len(l_sc) > 0 and float(np.max(l_sc)) >= SUPPRESSION_MATCH:
                        return True
        return False

    def growth_allowed(
        self,
        identity_id: int,
        similarity: float,
        margin: float,
        yaw: float,
        *,
        model_name: str | None = None,
        now_ts: float | None = None,
    ) -> bool:
        ident = self.identity_for(identity_id, model_name)
        if ident is None or ident.is_expired(now_ts) or len(ident.samples) >= MAX_SAMPLES_PER_IDENTITY:
            return False
        if similarity < GROWTH_MIN or margin < MARGIN:
            return False
        return all(abs(yaw - y) > GROWTH_POSE_DELTA_DEG for y in ident.sample_yaws) if ident.sample_yaws else True


def _finite_float(quality: dict, key: str, default: float) -> float | None:
    val = quality.get(key, default)
    if val is None:
        return None
    try:
        parsed = float(val)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _parse_bounded_override(
    val: float | None,
    default: float,
    *,
    min_value: float | None = None,
    exclusive_min: float | None = None,
    max_value: float | None = None,
) -> float | None:
    if val is None:
        return default
    if isinstance(val, bool):
        return None
    try:
        parsed = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed):
        return None
    if min_value is not None and parsed < min_value:
        return None
    if exclusive_min is not None and parsed <= exclusive_min:
        return None
    if max_value is not None and parsed > max_value:
        return None
    return parsed


def resolve_auto_enroll_thresholds(
    *,
    min_iod: float | None = None,
    max_yaw: float | None = None,
    min_score: float | None = None,
) -> tuple[float, float, float] | None:
    """Validate optional auto-enroll threshold overrides; return ``None`` if any is invalid.

    Enforces ``min_iod >= AUTO_ENROLL_MIN_IOD``, ``0.0 < max_yaw <= AUTO_ENROLL_MAX_YAW_LIMIT``,
    and ``AUTO_ENROLL_MIN_SCORE <= min_score <= 1.0``, rejecting ``bool``, non-finite, negative,
    and out-of-bounds values so junk crops can never pass.
    """
    eff_min_iod = _parse_bounded_override(min_iod, AUTO_ENROLL_MIN_IOD, min_value=AUTO_ENROLL_MIN_IOD)
    eff_max_yaw = _parse_bounded_override(
        max_yaw, AUTO_ENROLL_MAX_YAW, exclusive_min=0.0, max_value=AUTO_ENROLL_MAX_YAW_LIMIT
    )
    eff_min_score = _parse_bounded_override(
        min_score, AUTO_ENROLL_MIN_SCORE, min_value=AUTO_ENROLL_MIN_SCORE, max_value=1.0
    )
    if None in (eff_min_iod, eff_max_yaw, eff_min_score):
        return None
    assert eff_min_iod is not None and eff_max_yaw is not None and eff_min_score is not None
    return eff_min_iod, eff_max_yaw, eff_min_score


def auto_enroll_tier(
    quality: dict,
    *,
    min_iod: float | None = None,
    max_yaw: float | None = None,
    min_score: float | None = None,
) -> str | None:
    """Classify a live crop quality dict as ``"tier_a"``, ``"tier_b"``, or ``None``.

    Optional ``min_iod``, ``max_yaw``, and ``min_score`` overrides apply to Tier B
    and also tighten Tier A whenever stricter than Tier A defaults. Invalid,
    non-finite, boolean, or out-of-bounds override values fail closed (return ``None``).
    """
    if not isinstance(quality, dict):
        return None
    score = _finite_float(quality, "score", 0.0)
    iod_px = _finite_float(quality, "iod_px", 0.0)
    sharpness = _finite_float(quality, "sharpness", 0.0)
    yaw = _finite_float(quality, "yaw", 90.0)
    roll = _finite_float(quality, "roll", 0.0)
    pitch = _finite_float(quality, "pitch", 0.50)
    if None in (score, iod_px, sharpness, yaw, roll, pitch):
        return None
    assert score is not None and iod_px is not None and sharpness is not None
    assert yaw is not None and roll is not None and pitch is not None

    resolved = resolve_auto_enroll_thresholds(min_iod=min_iod, max_yaw=max_yaw, min_score=min_score)
    if resolved is None:
        return None
    eff_min_iod, eff_max_yaw, eff_min_score = resolved

    if (
        score >= max(TIER_A_MIN_SCORE, eff_min_score)
        and iod_px >= max(TIER_A_MIN_IOD, eff_min_iod)
        and abs(yaw) <= min(TIER_A_MAX_YAW, eff_max_yaw)
        and abs(roll) <= TIER_A_MAX_ROLL
        and TIER_A_PITCH_RANGE[0] <= pitch <= TIER_A_PITCH_RANGE[1]
        and sharpness >= TIER_A_MIN_SHARPNESS
    ):
        return "tier_a"
    if (
        score >= eff_min_score
        and iod_px >= eff_min_iod
        and abs(yaw) <= eff_max_yaw
        and abs(roll) <= AUTO_ENROLL_MAX_ROLL
        and AUTO_ENROLL_PITCH_RANGE[0] <= pitch <= AUTO_ENROLL_PITCH_RANGE[1]
        and sharpness >= AUTO_ENROLL_MIN_SHARPNESS
    ):
        return "tier_b"
    return None


def auto_enroll_skip_reason(
    quality: dict,
    *,
    min_iod: float | None = None,
    max_yaw: float | None = None,
    min_score: float | None = None,
) -> str:
    """Return a concise privacy-safe primary skip reason when ``auto_enroll_tier`` rejects."""
    if not isinstance(quality, dict):
        return "invalid_quality"
    score = _finite_float(quality, "score", 0.0)
    iod_px = _finite_float(quality, "iod_px", 0.0)
    sharpness = _finite_float(quality, "sharpness", 0.0)
    yaw = _finite_float(quality, "yaw", 90.0)
    roll = _finite_float(quality, "roll", 0.0)
    pitch = _finite_float(quality, "pitch", 0.50)
    resolved = resolve_auto_enroll_thresholds(min_iod=min_iod, max_yaw=max_yaw, min_score=min_score)
    if resolved is None or None in (score, iod_px, sharpness, yaw, roll, pitch):
        return "invalid_quality"
    eff_min_iod, eff_max_yaw, eff_min_score = resolved
    assert score is not None and iod_px is not None and sharpness is not None
    assert yaw is not None and roll is not None and pitch is not None
    if score < eff_min_score:
        return "low_score"
    if iod_px < eff_min_iod:
        return "low_iod"
    if abs(yaw) > eff_max_yaw:
        return "high_yaw"
    if abs(roll) > AUTO_ENROLL_MAX_ROLL:
        return "high_roll"
    if not (AUTO_ENROLL_PITCH_RANGE[0] <= pitch <= AUTO_ENROLL_PITCH_RANGE[1]):
        return "bad_pitch"
    if sharpness < AUTO_ENROLL_MIN_SHARPNESS:
        return "low_sharpness"
    return "invalid_quality"


def passes_auto_enroll_gate(
    quality: dict,
    *,
    min_iod: float | None = None,
    max_yaw: float | None = None,
    min_score: float | None = None,
) -> bool:
    return auto_enroll_tier(quality, min_iod=min_iod, max_yaw=max_yaw, min_score=min_score) is not None


@dataclass
class Sample:
    embedding: np.ndarray
    quality: dict
    ts: float
    thumb: bytes


def quality_weighted_mean(samples: Sequence[Sample]) -> np.ndarray:
    """Return L2-normalized mean embedding weighted by ``score * min(iod_px, 60.0)``."""
    if not samples:
        raise ValueError("samples must not be empty")
    vecs = [l2n(s.embedding).astype(np.float64, copy=False) for s in samples]
    weights: list[float] = []
    for s in samples:
        q = s.quality if isinstance(s.quality, dict) else {}
        score = _finite_float(q, "score", 0.0)
        iod = _finite_float(q, "iod_px", 0.0)
        if score is not None and iod is not None and score > 0.0 and iod > 0.0:
            weights.append(score * min(iod, 60.0))
        else:
            weights.append(0.0)
    if sum(weights) <= 0.0:
        weights = [1.0] * len(vecs)
    acc = np.zeros_like(vecs[0], dtype=np.float64)
    for vec, weight in zip(vecs, weights):
        acc += weight * vec
    return l2n(acc.astype(np.float32))


class TrackState:
    """Per (camera, track) decisions and enrollment samples."""

    def __init__(self) -> None:
        self.decisions: deque[int | None] = deque(maxlen=3)
        self.recent_uncertain: deque[float] = deque(maxlen=UNCERTAIN_WINDOW_SIZE)
        self.collected: list[Sample] = []
        self.collected_tiers: list[str | None] = []
        self.first_ts: float | None = None
        self.enrolled = False
        self.enroll_key: str | None = None
        self.last_seen = time.monotonic()
        self.last_recognized: tuple[int, float] | None = None

    @property
    def target_samples(self) -> int:
        if self.collected_tiers and all(t == "tier_a" for t in self.collected_tiers):
            return ENROLL_SAMPLES_FAST
        return ENROLL_SAMPLES

    @property
    def uncertain_count(self) -> int:
        return sum(1 for s in self.recent_uncertain if s >= UNCERTAIN_FLOOR)

    @property
    def uncertain_tripped(self) -> bool:
        if any(s >= UNCERTAIN_HARD_ABORT for s in self.recent_uncertain):
            return True
        return self.uncertain_count >= UNCERTAIN_WINDOW_ABORT_COUNT

    def record(self, identity_id: int | None) -> int | None:
        """Add a decision; return the identity once 2 of the last 3 agree."""
        self.decisions.append(identity_id)
        if identity_id is None:
            return None
        return identity_id if sum(1 for d in self.decisions if d == identity_id) >= 2 else None

    def record_novel_decision(self, similarity: float) -> None:
        """Record a quality-passing novel match in the sliding decision window."""
        self.recent_uncertain.append(float(similarity))

    def record_uncertain(self, similarity: float) -> bool:
        """Record an uncertain match; return True if collection must abort.

        Aborts immediately if ``similarity >= UNCERTAIN_HARD_ABORT`` (0.36) or
        at least ``UNCERTAIN_WINDOW_ABORT_COUNT`` (2) of the last
        ``UNCERTAIN_WINDOW_SIZE`` (5) quality-passing decisions are uncertain.
        """
        sim = float(similarity)
        self.recent_uncertain.append(sim)
        return sim >= UNCERTAIN_HARD_ABORT or self.uncertain_tripped

    def abort_collection(self, *, clear_uncertain: bool = True) -> None:
        self.collected.clear()
        self.collected_tiers.clear()
        self.first_ts = None
        if clear_uncertain:
            self.recent_uncertain.clear()

    def clear_enrolled(self) -> None:
        self.enrolled = False
        self.enroll_key = None

    def offer_sample(self, sample: Sample, *, tier: str | None = None) -> bool:
        """Keep a sample for enrollment if spaced and consistent; True when ready."""
        if self.collected and sample.ts - self.collected[-1].ts < ENROLL_SAMPLE_SPACING_S:
            return False
        resolved_tier = tier if tier is not None else auto_enroll_tier(sample.quality)
        all_tier_a = resolved_tier == "tier_a" and all(t == "tier_a" for t in self.collected_tiers)
        pairwise_min = PAIRWISE_MIN if all_tier_a else PAIRWISE_MIN_TIER_B
        sample_vec = l2n(sample.embedding)
        for other in self.collected:
            if float(np.dot(sample_vec, l2n(other.embedding))) < pairwise_min:
                self.abort_collection()  # inconsistent: probably a different person / track switch
                self.collected.append(sample)
                self.collected_tiers.append(resolved_tier)
                self.first_ts = sample.ts
                return False
        if not self.collected:
            self.first_ts = sample.ts
        self.collected.append(sample)
        self.collected_tiers.append(resolved_tier)
        return len(self.collected) >= self.target_samples


@dataclass
class _ProvisionalEntry:
    vectors: list[np.ndarray]
    added_at: float
    baseline_gallery_version: int | None = None
    tenant_id: int | None = None


class ProvisionalMap:
    """Identities announced for enrollment but not yet in the reloaded gallery."""

    def __init__(self, cap: int = PROVISIONAL_CAP, ttl: float = PROVISIONAL_TTL_S, clock=time.monotonic) -> None:
        self._items: dict[str, _ProvisionalEntry] = {}
        self._cap, self._ttl, self._clock = cap, ttl, clock

    def _prune(self) -> None:
        now = self._clock()
        for key in [k for k, entry in self._items.items() if now - entry.added_at > self._ttl]:
            del self._items[key]
        while len(self._items) > self._cap:
            del self._items[min(self._items, key=lambda k: self._items[k].added_at)]

    def add(
        self,
        key: str,
        emb: np.ndarray,
        *,
        baseline_gallery_version: int | None = None,
        tenant_id: int | None = None,
    ) -> None:
        self.add_bundle(
            key,
            [emb],
            baseline_gallery_version=baseline_gallery_version,
            tenant_id=tenant_id,
        )

    def add_bundle(
        self,
        key: str,
        embeddings: Sequence[np.ndarray],
        *,
        baseline_gallery_version: int | None = None,
        tenant_id: int | None = None,
    ) -> None:
        vecs = [v for e in embeddings if (v := l2n(e)).ndim == 1 and v.shape[0] > 0]
        if not vecs:
            self._prune()
            return
        self._items[key] = _ProvisionalEntry(
            vectors=vecs,
            added_at=self._clock(),
            baseline_gallery_version=baseline_gallery_version,
            tenant_id=tenant_id,
        )
        self._prune()

    def remove(self, key: str) -> bool:
        return self._items.pop(key, None) is not None

    def evict_below_version(self, tenant_id: int | None, version: int) -> int:
        self._prune()
        to_remove = [
            key
            for key, entry in self._items.items()
            if entry.baseline_gallery_version is not None
            and version > entry.baseline_gallery_version
            and (tenant_id is None or entry.tenant_id is None or entry.tenant_id == tenant_id)
        ]
        for key in to_remove:
            del self._items[key]
        return len(to_remove)

    def has_pending(self, tenant_id: int | None = None) -> bool:
        self._prune()
        if tenant_id is None:
            return bool(self._items)
        return any(
            entry.tenant_id is None or entry.tenant_id == tenant_id
            for entry in self._items.values()
        )

    def matches(
        self,
        emb: np.ndarray,
        threshold: float = UNCERTAIN_FLOOR,
        *,
        tenant_id: int | None = None,
    ) -> str | None:
        self._prune()
        emb = l2n(emb)
        if emb.ndim != 1 or emb.shape[0] == 0:
            return None
        best_key: str | None = None
        best_score = -math.inf
        for key, entry in self._items.items():
            if tenant_id is not None and entry.tenant_id is not None and entry.tenant_id != tenant_id:
                continue
            compatible = [v for v in entry.vectors if v.shape == emb.shape]
            if not compatible:
                continue
            score = max(float(np.dot(emb, v)) for v in compatible)
            if score >= threshold and score > best_score:
                best_score = score
                best_key = key
        return best_key

    def __len__(self) -> int:
        self._prune()
        return len(self._items)


@dataclass
class NovelFaceCluster:
    """Pending cross-track enrollment samples for one novel face on a camera."""

    cluster_id: int
    camera_id: int
    samples: list[Sample] = field(default_factory=list)
    tiers: list[str] = field(default_factory=list)
    mean: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=np.float32))
    first_ts: float = 0.0
    last_sample_ts: float = 0.0
    updated_at: float = 0.0

    @property
    def target_samples(self) -> int:
        if self.tiers and all(t == "tier_a" for t in self.tiers):
            return ENROLL_SAMPLES_FAST
        return ENROLL_SAMPLES


@dataclass
class _UncertainGuard:
    """Per-camera sliding-window uncertain tracker keyed by face embedding."""

    guard_id: int
    mean: np.ndarray
    recent_uncertain: deque[float] = field(
        default_factory=lambda: deque(maxlen=UNCERTAIN_WINDOW_SIZE)
    )
    last_ts: float | None = None
    updated_at: float | None = None

    @property
    def uncertain_count(self) -> int:
        return sum(1 for s in self.recent_uncertain if s >= UNCERTAIN_FLOOR)

    @property
    def tripped(self) -> bool:
        if any(s >= UNCERTAIN_HARD_ABORT for s in self.recent_uncertain):
            return True
        return self.uncertain_count >= UNCERTAIN_WINDOW_ABORT_COUNT


class NovelFaceClusterQueue:
    """Per-camera cross-track sample accumulator defeating ByteTrack ID churn.

    Groups novel face crops across track IDs using centroid matching, strict
    pairwise consistency against *every* sample already in the candidate
    cluster (preventing cluster-mean chaining drift), an ambiguity margin
    against the runner-up cluster in the same camera, and a sliding-window
    uncertain guard so oscillating existing identities cannot bypass track
    hysteresis via track-ID churn.
    """

    def __init__(
        self,
        cluster_match: float = NOVEL_CLUSTER_MATCH,
        ttl_s: float = NOVEL_CLUSTER_TTL_S,
        max_clusters_per_camera: int = NOVEL_CLUSTER_MAX_PER_CAMERA,
        *,
        margin: float = MARGIN,
        clock=None,
    ) -> None:
        self.cluster_match = float(cluster_match)
        self.ttl_s = float(ttl_s)
        self.max_clusters_per_camera = int(max_clusters_per_camera)
        self.margin = float(margin)
        self._clock = clock
        self._next_id = 1
        self._next_guard_id = 1
        self._by_camera: dict[int, OrderedDict[int, NovelFaceCluster]] = {}
        self._guards_by_camera: dict[int, OrderedDict[int, _UncertainGuard]] = {}

    def _prune_camera(
        self,
        camera_id: int,
        *,
        now: float | None = None,
        sample_ts: float | None = None,
    ) -> int:
        removed = 0
        clusters = self._by_camera.get(camera_id)
        if clusters:
            expired = [
                cid
                for cid, c in clusters.items()
                if (now is not None and now - c.updated_at > self.ttl_s)
                or (sample_ts is not None and sample_ts - c.last_sample_ts > self.ttl_s)
            ]
            for cid in expired:
                del clusters[cid]
            if not clusters:
                self._by_camera.pop(camera_id, None)
            removed = len(expired)

        guards = self._guards_by_camera.get(camera_id)
        if guards:
            expired_guards = [
                gid
                for gid, g in guards.items()
                if (now is not None and g.updated_at is not None and now - g.updated_at > self.ttl_s)
                or (sample_ts is not None and g.last_ts is not None and sample_ts - g.last_ts > self.ttl_s)
            ]
            for gid in expired_guards:
                del guards[gid]
            if not guards:
                self._guards_by_camera.pop(camera_id, None)
        return removed

    def prune(self, now: float | None = None) -> int:
        eff_now = now if now is not None else (self._clock() if self._clock is not None else None)
        if eff_now is None:
            return 0
        removed = 0
        for cam_id in list(set(self._by_camera) | set(self._guards_by_camera)):
            removed += self._prune_camera(cam_id, now=eff_now)
        return removed

    def _best_guard(self, camera_id: int, vec: np.ndarray) -> _UncertainGuard | None:
        guards = self._guards_by_camera.get(camera_id)
        if not guards:
            return None
        best: _UncertainGuard | None = None
        best_score = -1.0
        for guard in guards.values():
            if guard.mean.shape == vec.shape:
                sc = float(np.dot(vec, guard.mean))
                if sc >= self.cluster_match and sc > best_score:
                    best_score = sc
                    best = guard
        return best

    def _clear_guards_matching(self, camera_id: int, vec: np.ndarray, thresh: float) -> int:
        guards = self._guards_by_camera.get(camera_id)
        if not guards:
            return 0
        to_remove = [
            gid
            for gid, guard in guards.items()
            if guard.mean.shape == vec.shape and float(np.dot(vec, guard.mean)) >= thresh
        ]
        for gid in to_remove:
            del guards[gid]
        if not guards:
            self._guards_by_camera.pop(camera_id, None)
        return len(to_remove)

    def record_uncertain(
        self,
        camera_id: int,
        emb: np.ndarray,
        similarity: float,
        *,
        ts: float | None = None,
    ) -> bool:
        """Record an uncertain match for ``camera_id``; True if guard trips and clears clusters."""
        vec = l2n(emb)
        if vec.ndim != 1 or vec.shape[0] == 0:
            return False
        sim = float(similarity)
        now_ttl = self._clock() if self._clock is not None else ts
        self._prune_camera(camera_id, now=now_ttl, sample_ts=ts)

        cam_clusters = self._by_camera.get(camera_id)
        best_cluster: NovelFaceCluster | None = None
        best_cluster_score = -1.0
        if cam_clusters:
            for cluster in cam_clusters.values():
                if cluster.mean.shape == vec.shape:
                    sc = float(np.dot(vec, cluster.mean))
                    if sc >= self.cluster_match and sc > best_cluster_score:
                        best_cluster_score = sc
                        best_cluster = cluster

        guards = self._guards_by_camera.get(camera_id)
        guard = self._best_guard(camera_id, vec)
        if guard is None and self.max_clusters_per_camera > 0:
            if guards is None:
                guards = OrderedDict()
                self._guards_by_camera[camera_id] = guards
            gid = self._next_guard_id
            self._next_guard_id += 1
            guard = _UncertainGuard(
                guard_id=gid,
                mean=best_cluster.mean.copy() if best_cluster is not None else vec,
                recent_uncertain=deque(maxlen=UNCERTAIN_WINDOW_SIZE),
                last_ts=ts,
                updated_at=now_ttl,
            )
            guards[gid] = guard
            while len(guards) > self.max_clusters_per_camera:
                guards.popitem(last=False)

        if guard is not None:
            guard.recent_uncertain.append(sim)
            if ts is not None:
                guard.last_ts = ts
            if now_ttl is not None:
                guard.updated_at = now_ttl
            assert guards is not None
            guards.move_to_end(guard.guard_id)

        tripped = sim >= UNCERTAIN_HARD_ABORT or (guard is not None and guard.tripped)
        if tripped:
            self.clear_matching(camera_id, vec, threshold=PAIRWISE_MIN)
        return tripped

    def check_novel_guard(
        self,
        camera_id: int,
        emb: np.ndarray,
        similarity: float = 0.0,
        *,
        ts: float | None = None,
    ) -> bool:
        """Advance any matching camera-level uncertain guard; True while enrollment is held."""
        vec = l2n(emb)
        if vec.ndim != 1 or vec.shape[0] == 0:
            return False
        now_ttl = self._clock() if self._clock is not None else ts
        self._prune_camera(camera_id, now=now_ttl, sample_ts=ts)
        guard = self._best_guard(camera_id, vec)
        if guard is None:
            return False
        guard.recent_uncertain.append(float(similarity))
        if ts is not None:
            guard.last_ts = ts
        if now_ttl is not None:
            guard.updated_at = now_ttl
        guards = self._guards_by_camera.get(camera_id)
        if guards is not None:
            if guard.uncertain_count == 0:
                guards.pop(guard.guard_id, None)
                if not guards:
                    self._guards_by_camera.pop(camera_id, None)
                return False
            guards.move_to_end(guard.guard_id)
        return guard.tripped

    def offer(
        self,
        camera_id: int,
        sample: Sample,
        *,
        tier: str,
        min_spacing_s: float = ENROLL_SAMPLE_SPACING_S,
        similarity: float = 0.0,
        check_guard: bool = True,
    ) -> tuple[str, list[Sample] | None]:
        """Offer one gated novel crop; returns ``(status, samples_or_none)``.

        Status is one of
        ``"queued" | "skipped_ambiguous" | "skipped_uncertain" | "too_soon" | "ready"``.
        """
        emb = l2n(sample.embedding)
        if emb.ndim != 1 or emb.shape[0] == 0:
            return "skipped_ambiguous", None
        now_ttl = self._clock() if self._clock is not None else sample.ts
        self._prune_camera(camera_id, now=now_ttl, sample_ts=sample.ts)
        if check_guard and self.check_novel_guard(camera_id, emb, similarity, ts=sample.ts):
            return "skipped_uncertain", None
        cam_clusters = self._by_camera.get(camera_id)

        scores: list[tuple[float, NovelFaceCluster]] = []
        if cam_clusters:
            for cluster in cam_clusters.values():
                if cluster.mean.shape == emb.shape:
                    scores.append((float(np.dot(emb, cluster.mean)), cluster))
            scores.sort(key=lambda item: item[0], reverse=True)

        if not scores or scores[0][0] < self.cluster_match:
            if self.max_clusters_per_camera <= 0:
                return "queued", None
            if cam_clusters is None:
                cam_clusters = OrderedDict()
                self._by_camera[camera_id] = cam_clusters
            cid = self._next_id
            self._next_id += 1
            cluster = NovelFaceCluster(
                cluster_id=cid,
                camera_id=camera_id,
                samples=[sample],
                tiers=[tier],
                mean=emb,
                first_ts=sample.ts,
                last_sample_ts=sample.ts,
                updated_at=now_ttl,
            )
            cam_clusters[cid] = cluster
            while len(cam_clusters) > self.max_clusters_per_camera:
                cam_clusters.popitem(last=False)
            return "queued", None

        top1, best = scores[0]
        top2 = scores[1][0] if len(scores) > 1 else -1.0
        if top1 - top2 < self.margin:
            return "skipped_ambiguous", None

        all_tier_a = tier == "tier_a" and all(t == "tier_a" for t in best.tiers)
        pairwise_min = PAIRWISE_MIN if all_tier_a else PAIRWISE_MIN_TIER_B
        for existing in best.samples:
            existing_vec = l2n(existing.embedding)
            if existing_vec.shape != emb.shape or float(np.dot(emb, existing_vec)) < pairwise_min:
                return "skipped_ambiguous", None

        if sample.ts - best.last_sample_ts < min_spacing_s:
            return "too_soon", None

        best.samples.append(sample)
        best.tiers.append(tier)
        best.last_sample_ts = sample.ts
        best.updated_at = now_ttl
        best.mean = quality_weighted_mean(best.samples)
        assert cam_clusters is not None
        cam_clusters.move_to_end(best.cluster_id)

        if len(best.samples) >= best.target_samples:
            del cam_clusters[best.cluster_id]
            if not cam_clusters:
                self._by_camera.pop(camera_id, None)
            self._clear_guards_matching(camera_id, best.mean, PAIRWISE_MIN)
            return "ready", list(best.samples)
        return "queued", None

    def clear_matching(
        self,
        camera_id: int,
        emb: np.ndarray,
        *,
        threshold: float | None = None,
        clear_guards: bool = False,
    ) -> int:
        vec = l2n(emb)
        if vec.ndim != 1 or vec.shape[0] == 0:
            return 0
        thresh = self.cluster_match if threshold is None else float(threshold)
        if clear_guards:
            self._clear_guards_matching(camera_id, vec, thresh)
        clusters = self._by_camera.get(camera_id)
        if not clusters:
            return 0
        to_remove: list[int] = []
        for cid, cluster in clusters.items():
            matched = cluster.mean.shape == vec.shape and float(np.dot(vec, cluster.mean)) >= thresh
            if not matched:
                for sample in cluster.samples:
                    s_vec = l2n(sample.embedding)
                    if s_vec.shape == vec.shape and float(np.dot(vec, s_vec)) >= thresh:
                        matched = True
                        break
            if matched:
                to_remove.append(cid)
        for cid in to_remove:
            del clusters[cid]
        if not clusters:
            self._by_camera.pop(camera_id, None)
        return len(to_remove)

    def active_count(self, camera_id: int | None = None) -> int:
        self.prune()
        if camera_id is None:
            return sum(len(clusters) for clusters in self._by_camera.values())
        return len(self._by_camera.get(camera_id, ()))

    def active_counts_by_camera(self) -> dict[int, int]:
        self.prune()
        return {cam_id: len(clusters) for cam_id, clusters in self._by_camera.items() if clusters}

    def __len__(self) -> int:
        return self.active_count()


def worker_enroll_decision(
    gallery: Gallery,
    embeddings: list[np.ndarray],
    *,
    qualities: Sequence[dict] | None = None,
    model_name: str | None = None,
    now_ts: float | None = None,
) -> tuple[str, int | None, float]:
    """Server-side dedup at persist time (panel round 2, binding).

    Returns ("create" | "attach" | "discard" | "suppressed", identity_id, top1).
    """
    eff_now = time.time() if now_ts is None else float(now_ts)
    if qualities is not None and len(qualities) == len(embeddings):
        mean = quality_weighted_mean(
            [Sample(e, q if isinstance(q, dict) else {}, 0.0, b"") for e, q in zip(embeddings, qualities)]
        )
    else:
        mean = l2n(np.mean([l2n(e) for e in embeddings], axis=0))
    if any(gallery.is_suppressed(e, model_name=model_name) for e in embeddings) or gallery.is_suppressed(
        mean, model_name=model_name
    ):
        return "suppressed", None, 0.0
    scores = []
    for ident in gallery.identities_for_model(model_name).values():
        if ident.is_expired(eff_now):
            continue
        compatible = [s for s in ident.samples if s.shape == mean.shape]
        if compatible:
            scores.append((max(float(np.dot(mean, s)) for s in compatible), ident.identity_id))
    scores.sort(reverse=True)
    top1, best = scores[0] if scores else (-1.0, None)
    top2 = scores[1][0] if len(scores) > 1 else -1.0
    if top1 < UNCERTAIN_FLOOR:
        return "create", None, top1
    if top1 >= GROWTH_MIN and top1 - top2 >= MARGIN:
        return "attach", best, top1
    return "discard", best, top1
