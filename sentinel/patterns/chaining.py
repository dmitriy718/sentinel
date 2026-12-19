"""Bounded per-camera anonymous multi-cue precursor chaining.

Tracks short-horizon temporal chains of observable physical cues within a
sliding window (default ``45.0 s``):

* ``evasive_shielding -> concealment_egress``
* ``evasive_shielding -> rapid_approach``
* ``rapid_approach -> contact_impulse``
* ``concealment_egress -> multi_person_rapid_movement``

Multi-hop chains along the same transition graph (for example
``evasive_shielding -> rapid_approach -> contact_impulse``) are supported as
long as every retained stage falls inside ``window_s``.

Privacy & copy invariants
-------------------------
* Raw tracker IDs are immediately transformed into per-instance keyed
  BLAKE2s ephemeral tokens and are never stored in memory, emitted in
  payloads, or rendered in trace text.
* This module never imports ``sentinel.faces`` or reads face identity state.
* Operator trace fragments contain zero ``BANNED_WORDS`` and zero ``%``.
"""

from __future__ import annotations

import hashlib
import math
import secrets
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass, field

from sentinel.patterns.catalog import PATTERNS

#: Allowed directed precursor -> follow-on transitions (every key/value is in ``PATTERNS``).
CHAIN_TRANSITIONS: dict[str, frozenset[str]] = {
    "evasive_shielding": frozenset({"concealment_egress", "rapid_approach"}),
    "rapid_approach": frozenset({"contact_impulse"}),
    "concealment_egress": frozenset({"multi_person_rapid_movement"}),
}

_CHAIN_PREDECESSORS: dict[str, frozenset[str]] = {}
for _src, _targets in CHAIN_TRANSITIONS.items():
    for _dst in _targets:
        _CHAIN_PREDECESSORS[_dst] = _CHAIN_PREDECESSORS.get(_dst, frozenset()) | {_src}

_CHAIN_START_PATTERNS: frozenset[str] = frozenset(CHAIN_TRANSITIONS.keys())
_CHAIN_PARTICIPANTS: frozenset[str] = _CHAIN_START_PATTERNS | frozenset(_CHAIN_PREDECESSORS.keys())

DEFAULT_CHAIN_WINDOW_S = 45.0
DEFAULT_MIN_CHAIN_LEN = 2
MAX_CHAIN_STAGES = 6


@dataclass(frozen=True)
class _StageStep:
    pattern: str
    score: float
    ts: float


@dataclass
class _TokenMemory:
    by_last_pattern: dict[str, tuple[_StageStep, ...]] = field(default_factory=dict)
    last_ts: float = -math.inf


@dataclass(frozen=True)
class ChainMatch:
    """Matched multi-cue precursor chain with bounded compound confidence."""

    chain_stages: tuple[str, ...]
    compound_confidence: float
    span_s: float

    def format_trace(self) -> str:
        """Compact operator trace fragment with zero banned words, PII, or '%'."""
        seq = " -> ".join(self.chain_stages)
        return f"chain={seq} compound={self.compound_confidence:.2f} span={self.span_s:.1f}s"


def _compute_compound_confidence(steps: tuple[_StageStep, ...], *, now_ts: float, window_s: float) -> float:
    """Noisy-OR combination with linear recency decay over ``window_s`` in ``[0.0, 1.0]``."""
    survival = 1.0
    inv_window = 1.0 / max(window_s, 1e-6)
    for idx, step in enumerate(steps):
        p = min(1.0, max(0.0, float(step.score)))
        if idx == len(steps) - 1:
            weight = 1.0
        else:
            dt = max(0.0, now_ts - step.ts)
            weight = max(0.25, 1.0 - 0.5 * min(1.0, dt * inv_window))
        eff = min(1.0, max(0.0, p * weight))
        survival *= 1.0 - eff
    return round(min(1.0, max(0.0, 1.0 - survival)), 4)


class PrecursorChainTracker:
    """Bounded per-camera anonymous trajectory chain tracker."""

    def __init__(
        self,
        window_s: float = DEFAULT_CHAIN_WINDOW_S,
        min_chain_len: int = DEFAULT_MIN_CHAIN_LEN,
        *,
        max_entries_per_camera: int = 256,
        max_cameras: int = 128,
    ) -> None:
        if not math.isfinite(float(window_s)) or float(window_s) <= 0.0:
            raise ValueError("window_s must be finite and positive")
        if int(min_chain_len) < 2 or int(min_chain_len) > MAX_CHAIN_STAGES:
            raise ValueError(f"min_chain_len must be in [2, {MAX_CHAIN_STAGES}]")
        if int(max_entries_per_camera) < 1:
            raise ValueError("max_entries_per_camera must be >= 1")
        if int(max_cameras) < 1:
            raise ValueError("max_cameras must be >= 1")

        self.window_s = float(window_s)
        self.min_chain_len = int(min_chain_len)
        self.max_entries_per_camera = int(max_entries_per_camera)
        self.max_cameras = int(max_cameras)
        self._salt = secrets.token_bytes(16)
        self._cameras: OrderedDict[int, OrderedDict[str, _TokenMemory]] = OrderedDict()

    def _ephemeral_token(self, camera_id: int, raw_key: int | str) -> str:
        msg = f"{int(camera_id)}:{raw_key}".encode("utf-8")
        return hashlib.blake2s(msg, key=self._salt, digest_size=12).hexdigest()

    def _resolve_tokens(
        self,
        camera_id: int,
        subject_keys: Iterable[int | str] | None,
    ) -> list[str]:
        if subject_keys is None:
            return [self._ephemeral_token(camera_id, "__camera__")]
        tokens: list[str] = []
        seen: set[str] = set()
        for key in subject_keys:
            tok = self._ephemeral_token(camera_id, key)
            if tok not in seen:
                seen.add(tok)
                tokens.append(tok)
        if not tokens:
            return [self._ephemeral_token(camera_id, "__camera__")]
        return tokens

    def _prune_camera(self, cam_map: OrderedDict[str, _TokenMemory], now_ts: float) -> None:
        cutoff = now_ts - self.window_s
        dead_tokens: list[str] = []
        for tok, mem in cam_map.items():
            dead_pats: list[str] = []
            for pat, steps in mem.by_last_pattern.items():
                fresh = tuple(s for s in steps if s.ts >= cutoff)
                if not fresh:
                    dead_pats.append(pat)
                elif len(fresh) != len(steps):
                    mem.by_last_pattern[pat] = fresh
            for pat in dead_pats:
                del mem.by_last_pattern[pat]
            if not mem.by_last_pattern:
                dead_tokens.append(tok)
            else:
                mem.last_ts = max(s[-1].ts for s in mem.by_last_pattern.values())
        for tok in dead_tokens:
            del cam_map[tok]

    def observe(
        self,
        camera_id: int,
        pattern: str,
        score: float,
        ts: float,
        *,
        subject_keys: Iterable[int | str] | None = None,
    ) -> ChainMatch | None:
        """Record a fired pattern event and return a :class:`ChainMatch` if chained."""
        if pattern not in PATTERNS or pattern not in _CHAIN_PARTICIPANTS:
            return None
        score_f = float(score)
        ts_f = float(ts)
        if not (math.isfinite(score_f) and math.isfinite(ts_f)):
            return None
        score_clamped = min(1.0, max(0.0, score_f))

        cam_id = int(camera_id)
        cam_map = self._cameras.get(cam_id)
        if cam_map is None:
            cam_map = OrderedDict()
            self._cameras[cam_id] = cam_map
        else:
            self._cameras.move_to_end(cam_id)
        while len(self._cameras) > self.max_cameras:
            self._cameras.popitem(last=False)

        self._prune_camera(cam_map, ts_f)

        tokens = self._resolve_tokens(cam_id, subject_keys)
        current_step = _StageStep(pattern=pattern, score=score_clamped, ts=ts_f)
        valid_preds = _CHAIN_PREDECESSORS.get(pattern, frozenset())

        best_chain: tuple[_StageStep, ...] | None = None
        best_rank: tuple[int, float, float] | None = None

        if valid_preds:
            for tok in tokens:
                mem = cam_map.get(tok)
                if mem is None:
                    continue
                for pred_pat in valid_preds:
                    prior_steps = mem.by_last_pattern.get(pred_pat)
                    if not prior_steps:
                        continue
                    fresh_prefix = tuple(
                        s for s in prior_steps if 0.0 <= (ts_f - s.ts) <= self.window_s
                    )
                    if not fresh_prefix or fresh_prefix[-1].pattern != pred_pat:
                        continue
                    # Prevent duplicate stage cycles if graph is ever extended.
                    if any(s.pattern == pattern for s in fresh_prefix):
                        continue
                    candidate = (*fresh_prefix, current_step)[-MAX_CHAIN_STAGES:]
                    conf = _compute_compound_confidence(candidate, now_ts=ts_f, window_s=self.window_s)
                    rank = (len(candidate), conf, candidate[-2].ts)
                    if best_rank is None or rank > best_rank:
                        best_rank = rank
                        best_chain = candidate

        # Persist state only when this pattern can act as a future precursor.
        if pattern in _CHAIN_START_PATTERNS:
            chain_to_store = best_chain if best_chain is not None else (current_step,)
            for tok in tokens:
                mem = cam_map.get(tok)
                if mem is None:
                    mem = _TokenMemory()
                    cam_map[tok] = mem
                else:
                    cam_map.move_to_end(tok)
                existing = mem.by_last_pattern.get(pattern)
                if existing is None or ts_f >= existing[-1].ts:
                    mem.by_last_pattern[pattern] = chain_to_store
                mem.last_ts = max(mem.last_ts, ts_f)
            while len(cam_map) > self.max_entries_per_camera:
                cam_map.popitem(last=False)
        elif not cam_map:
            self._cameras.pop(cam_id, None)

        if best_chain is None or len(best_chain) < self.min_chain_len:
            return None

        compound = _compute_compound_confidence(best_chain, now_ts=ts_f, window_s=self.window_s)
        span_s = max(0.0, best_chain[-1].ts - best_chain[0].ts)
        return ChainMatch(
            chain_stages=tuple(s.pattern for s in best_chain),
            compound_confidence=compound,
            span_s=round(span_s, 3),
        )

    def forget_camera(self, camera_id: int) -> None:
        self._cameras.pop(int(camera_id), None)

    def prune(self, now_ts: float) -> None:
        ts_f = float(now_ts)
        if not math.isfinite(ts_f):
            return
        empty_cams: list[int] = []
        for cam_id, cam_map in self._cameras.items():
            self._prune_camera(cam_map, ts_f)
            if not cam_map:
                empty_cams.append(cam_id)
        for cam_id in empty_cams:
            del self._cameras[cam_id]

    def clear(self) -> None:
        self._cameras.clear()


__all__ = [
    "CHAIN_TRANSITIONS",
    "DEFAULT_CHAIN_WINDOW_S",
    "DEFAULT_MIN_CHAIN_LEN",
    "MAX_CHAIN_STAGES",
    "ChainMatch",
    "PrecursorChainTracker",
]
