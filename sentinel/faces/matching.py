"""Identity matching and automatic-enrollment decisions (pure, no I/O).

Bands (panel-approved; similarity is cosine on L2-normalised SFace embeddings,
an uncalibrated score, never shown as a percentage):

* ``>= RECOGNIZED`` with identity margin ``>= MARGIN``: a candidate match.
  A track is *recognised* once 2 of its last 3 decisions agree.
* ``UNCERTAIN_FLOOR <= top-1 < RECOGNIZED`` (or margin too small): uncertain,
  so the person is neither recognised nor enrolled.
* ``< UNCERTAIN_FLOOR`` (= the novelty threshold): a new person. Only on
  consented cameras with auto-enrollment on does this start sample collection.

Automatic enrollment needs 3 samples, each at least 1 s apart, all passing the
stricter auto-enroll quality gate, agreeing with each other (pairwise cosine at
least ``PAIRWISE_MIN``), collected without a box jump or overlap on the track,
and not matching a suppression template.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field

import numpy as np

from sentinel.utils.vector_search import VectorMatrixIndex, l2_normalize_vec

RECOGNIZED = 0.42
MARGIN = 0.05
UNCERTAIN_FLOOR = 0.30
GROWTH_MIN = 0.55
GROWTH_POSE_DELTA_DEG = 10.0
MAX_SAMPLES_PER_IDENTITY = 5
SUPPRESSION_MATCH = 0.42
PAIRWISE_MIN = 0.50
ENROLL_SAMPLES = 3
ENROLL_SAMPLE_SPACING_S = 1.0
AUTO_ENROLL_MIN_IOD = 40.0
AUTO_ENROLL_MAX_YAW = 15.0
AUTO_ENROLL_MIN_SHARPNESS = 60.0
AUTO_ENROLL_MIN_SCORE = 0.90
PROVISIONAL_CAP = 256
PROVISIONAL_TTL_S = 120.0
STRONG_ABOVE = 0.55


def l2n(vec: np.ndarray) -> np.ndarray:
    return l2_normalize_vec(vec)


def band_for(similarity: float) -> str:
    if similarity >= STRONG_ABOVE:
        return "strong"
    if similarity >= RECOGNIZED:
        return "possible"
    return "weak"


@dataclass
class Identity:
    identity_id: int
    samples: list[np.ndarray]
    sample_yaws: list[float] = field(default_factory=list)
    provisional: bool = False
    model_name: str = "sface-2021dec"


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
    ) -> None:
        self.model_name = model_name
        self.identities = {i.identity_id: i for i in identities}
        # Partition identities by model_name so 128-d legacy and 512-d clean embeddings never mix
        self._by_model: dict[str, list[Identity]] = {}
        for ident in identities:
            self._by_model.setdefault(ident.model_name, []).append(ident)
        self.suppression = [l2n(t) for t in suppression]
        self.suppression_by_model: dict[str, list[np.ndarray]] = {
            m: [l2n(t) for t in lst]
            for m, lst in (suppression_by_model or {model_name: suppression}).items()
        }
        self.version = version
        self._match_indices: dict[tuple[str | None, int], tuple[list[int], VectorMatrixIndex]] = {}
        self._supp_indices: dict[tuple[str | None, int], VectorMatrixIndex] = {}
        self._build_vector_indices()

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

    def match(self, emb: np.ndarray, *, model_name: str | None = None) -> MatchResult:
        emb = l2n(emb)
        dim = int(emb.shape[0]) if emb.ndim == 1 else 0
        target_model = model_name or self.model_name
        bucket_key: str | None = target_model if target_model in self._by_model else (None if model_name is None else target_model)
        indexed = self._match_indices.get((bucket_key, dim))
        if indexed is not None:
            id_list, vec_idx = indexed
            g_scores = vec_idx.group_max_scores(emb, len(id_list))
            scores = [(float(g_scores[i]), id_list[i]) for i in range(len(id_list)) if g_scores[i] > -1.5]
        else:
            candidates = self._by_model.get(target_model)
            if candidates is None and model_name is None:
                candidates = list(self.identities.values())
            scores = []
            for ident in candidates or ():
                compatible = [s for s in ident.samples if s.shape == emb.shape]
                if compatible:
                    scores.append((max(float(np.dot(emb, s)) for s in compatible), ident.identity_id))
        scores.sort(reverse=True)
        top1, best = scores[0] if scores else (-1.0, None)
        top2 = scores[1][0] if len(scores) > 1 else -1.0
        if top1 >= RECOGNIZED and top1 - top2 >= MARGIN:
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
        key_model: str | None = target_model if target_model in self.suppression_by_model else None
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

    def growth_allowed(self, identity_id: int, similarity: float, margin: float, yaw: float) -> bool:
        ident = self.identities.get(identity_id)
        if ident is None or len(ident.samples) >= MAX_SAMPLES_PER_IDENTITY:
            return False
        if similarity < GROWTH_MIN or margin < MARGIN:
            return False
        return all(abs(yaw - y) > GROWTH_POSE_DELTA_DEG for y in ident.sample_yaws) if ident.sample_yaws else True


def passes_auto_enroll_gate(quality: dict) -> bool:
    return (
        float(quality.get("iod_px", 0)) >= AUTO_ENROLL_MIN_IOD
        and abs(float(quality.get("yaw", 90))) <= AUTO_ENROLL_MAX_YAW
        and float(quality.get("sharpness", 0)) >= AUTO_ENROLL_MIN_SHARPNESS
        and float(quality.get("score", 0)) >= AUTO_ENROLL_MIN_SCORE
    )


@dataclass
class Sample:
    embedding: np.ndarray
    quality: dict
    ts: float
    thumb: bytes


class TrackState:
    """Per (camera, track) decisions and enrollment samples."""

    def __init__(self) -> None:
        self.decisions: deque[int | None] = deque(maxlen=3)
        self.collected: list[Sample] = []
        self.first_ts: float | None = None
        self.enrolled = False
        self.last_seen = time.monotonic()
        self.last_recognized: tuple[int, float] | None = None

    def record(self, identity_id: int | None) -> int | None:
        """Add a decision; return the identity once 2 of the last 3 agree."""
        self.decisions.append(identity_id)
        if identity_id is None:
            return None
        return identity_id if sum(1 for d in self.decisions if d == identity_id) >= 2 else None

    def abort_collection(self) -> None:
        self.collected.clear()
        self.first_ts = None

    def offer_sample(self, sample: Sample) -> bool:
        """Keep a sample for enrollment if spaced and consistent; True when ready."""
        if self.collected and sample.ts - self.collected[-1].ts < ENROLL_SAMPLE_SPACING_S:
            return False
        for other in self.collected:
            if float(np.dot(l2n(sample.embedding), l2n(other.embedding))) < PAIRWISE_MIN:
                self.abort_collection()  # inconsistent: probably a different person / track switch
                self.collected.append(sample)
                self.first_ts = sample.ts
                return False
        if not self.collected:
            self.first_ts = sample.ts
        self.collected.append(sample)
        return len(self.collected) >= ENROLL_SAMPLES


class ProvisionalMap:
    """Identities announced for enrollment but not yet in the reloaded gallery."""

    def __init__(self, cap: int = PROVISIONAL_CAP, ttl: float = PROVISIONAL_TTL_S, clock=time.monotonic) -> None:
        self._items: dict[str, tuple[np.ndarray, float]] = {}
        self._cap, self._ttl, self._clock = cap, ttl, clock

    def _prune(self) -> None:
        now = self._clock()
        for key in [k for k, (_, t) in self._items.items() if now - t > self._ttl]:
            del self._items[key]
        while len(self._items) > self._cap:
            del self._items[min(self._items, key=lambda k: self._items[k][1])]

    def add(self, key: str, emb: np.ndarray) -> None:
        self._items[key] = (l2n(emb), self._clock())
        self._prune()

    def matches(self, emb: np.ndarray, threshold: float = RECOGNIZED) -> str | None:
        self._prune()
        emb = l2n(emb)
        for key, (vec, _) in self._items.items():
            if float(np.dot(emb, vec)) >= threshold:
                return key
        return None

    def __len__(self) -> int:
        self._prune()
        return len(self._items)


def worker_enroll_decision(gallery: Gallery, embeddings: list[np.ndarray]) -> tuple[str, int | None, float]:
    """Server-side dedup at persist time (panel round 2, binding).

    Returns ("create" | "attach" | "discard" | "suppressed", identity_id, top1).
    """
    mean = l2n(np.mean([l2n(e) for e in embeddings], axis=0))
    if any(gallery.is_suppressed(e) for e in embeddings) or gallery.is_suppressed(mean):
        return "suppressed", None, 0.0
    scores = []
    for ident in gallery.identities.values():
        if ident.samples:
            scores.append((max(float(np.dot(mean, s)) for s in ident.samples), ident.identity_id))
    scores.sort(reverse=True)
    top1, best = scores[0] if scores else (-1.0, None)
    top2 = scores[1][0] if len(scores) > 1 else -1.0
    if top1 < UNCERTAIN_FLOOR:
        return "create", None, top1
    if top1 >= GROWTH_MIN and top1 - top2 >= MARGIN:
        return "attach", best, top1
    return "discard", best, top1
