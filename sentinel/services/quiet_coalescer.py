"""Calm signal coalescing, hysteresis gating, and corroboration engine.

Keeps Sentinel 4.0 quiet under transient glitches, moths/headlights, or
repeated duplicate triggers across tamper, depth, radar, thermal, acoustic,
VLM, and cross-camera predictors. Alerts emit ONLY on confirmed state
transitions or corroborated cross-modality evidence.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import threading
import time
from typing import Any


@dataclass(frozen=True)
class CoalescedDecision:
    """Outcome from evaluating one camera signal through hysteresis & cooldown."""

    emit: bool
    active: bool
    confirmed: bool
    transition: str  # "none" | "pending" | "entered" | "suppressed" | "cleared"
    suppressed_count: int = 0
    corroborated: bool = False
    summary: str = ""


@dataclass
class _SignalState:
    first_active_ts: float | None = None
    last_active_ts: float | None = None
    last_emit_ts: float | None = None
    confirmed: bool = False
    suppressed_count: int = 0
    last_meta: dict[str, Any] = field(default_factory=dict)


class QuietCoalescer:
    """Thread-safe per-(camera, signal) hysteresis + cooldown + corroboration gate."""

    def __init__(
        self,
        *,
        hold_s: float = 2.0,
        clear_hysteresis_s: float = 2.0,
        cooldown_s: float = 120.0,
        corroboration_window_s: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.hold_s = max(0.0, float(hold_s))
        self.clear_hysteresis_s = max(0.0, float(clear_hysteresis_s))
        self.cooldown_s = max(0.0, float(cooldown_s))
        self.corroboration_window_s = max(0.0, float(corroboration_window_s))
        self._clock = clock
        self._lock = threading.Lock()
        self._states: dict[tuple[int, str], _SignalState] = {}

    def _corroborated_locked(self, cam: int, signal_kind: str, now: float) -> bool:
        for (c, kind), st in self._states.items():
            if c != cam or kind == signal_kind:
                continue
            if st.last_active_ts is not None and (now - st.last_active_ts) <= self.corroboration_window_s:
                return True
        return False

    def evaluate(
        self,
        camera_id: int,
        signal_kind: str,
        *,
        active: bool,
        ts: float | None = None,
        confidence: float = 1.0,
        meta: dict[str, Any] | None = None,
    ) -> CoalescedDecision:
        cam = int(camera_id)
        kind = str(signal_kind)
        now = float(self._clock() if ts is None else ts)

        with self._lock:
            st = self._states.setdefault((cam, kind), _SignalState())
            if meta:
                st.last_meta = dict(meta)

            if active:
                if st.first_active_ts is None:
                    st.first_active_ts = now
                st.last_active_ts = now
                held = (now - st.first_active_ts) >= self.hold_s
                corroborated = self._corroborated_locked(cam, kind, now)

                if not st.confirmed and not (held or corroborated):
                    return CoalescedDecision(
                        emit=False,
                        active=True,
                        confirmed=False,
                        transition="pending",
                        suppressed_count=st.suppressed_count,
                        corroborated=corroborated,
                        summary=f"{kind}:pending",
                    )

                if not st.confirmed:
                    st.confirmed = True
                    st.last_emit_ts = now
                    st.suppressed_count = 0
                    return CoalescedDecision(
                        emit=True,
                        active=True,
                        confirmed=True,
                        transition="entered",
                        suppressed_count=0,
                        corroborated=corroborated,
                        summary=f"{kind}:entered(conf={confidence:.2f})",
                    )

                # Already confirmed: suppress repeats while inside cooldown window
                if st.last_emit_ts is not None and (now - st.last_emit_ts) < self.cooldown_s:
                    st.suppressed_count += 1
                    return CoalescedDecision(
                        emit=False,
                        active=True,
                        confirmed=True,
                        transition="suppressed",
                        suppressed_count=st.suppressed_count,
                        corroborated=corroborated,
                        summary=f"{kind}:suppressed({st.suppressed_count})",
                    )

                st.last_emit_ts = now
                suppressed = st.suppressed_count
                st.suppressed_count = 0
                return CoalescedDecision(
                    emit=True,
                    active=True,
                    confirmed=True,
                    transition="entered",
                    suppressed_count=suppressed,
                    corroborated=corroborated,
                    summary=f"{kind}:re_emitted(after={suppressed})",
                )

            # Inactive signal
            st.first_active_ts = None
            if not st.confirmed:
                return CoalescedDecision(
                    emit=False,
                    active=False,
                    confirmed=False,
                    transition="none",
                    suppressed_count=st.suppressed_count,
                )

            if st.last_active_ts is not None and (now - st.last_active_ts) < self.clear_hysteresis_s:
                return CoalescedDecision(
                    emit=False,
                    active=False,
                    confirmed=True,
                    transition="none",
                    suppressed_count=st.suppressed_count,
                )

            st.confirmed = False
            suppressed = st.suppressed_count
            st.suppressed_count = 0
            return CoalescedDecision(
                emit=False,
                active=False,
                confirmed=False,
                transition="cleared",
                suppressed_count=suppressed,
                summary=f"{kind}:cleared",
            )

    def reset_camera(self, camera_id: int) -> None:
        cam = int(camera_id)
        with self._lock:
            for key in [k for k in self._states if k[0] == cam]:
                del self._states[key]
