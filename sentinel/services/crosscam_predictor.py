"""Cross-camera handover trajectory prediction and downstream P1 pre-warm hints (F4.08).

Uses strictly anonymized topological adjacency & kinematic velocity vectors;
never imports face modules or attaches identities to handover predictions.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import threading
from typing import Any

from sentinel.services.quiet_coalescer import QuietCoalescer


@dataclass(frozen=True)
class PredictedHandover:
    """Ranked downstream camera arrival forecast for an exiting subject."""

    source_camera_id: int
    target_camera_id: int
    probability: float
    eta_min_s: float
    eta_max_s: float
    prewarm_window_s: float
    exit_edge: str  # "left" | "right" | "top" | "bottom"


class CrossCamPredictor:
    """Predicts downstream camera handovers using boundary kinematics & learned edge priors."""

    def __init__(
        self,
        handover_manager: Any,
        *,
        boundary_margin: float = 0.12,
        min_outward_speed: float = 0.02,
        coalescer: QuietCoalescer | None = None,
    ) -> None:
        self.handover_manager = handover_manager
        self.boundary_margin = float(boundary_margin)
        self.min_outward_speed = float(min_outward_speed)
        self._coalescer = coalescer or QuietCoalescer(hold_s=0.0, cooldown_s=5.0)
        self._lock = threading.Lock()
        # (from_cam, to_cam) -> [count, ema_transit_s]
        self._edge_stats: dict[tuple[int, int], list[float]] = {}

    def observe_handover(self, from_camera_id: int, to_camera_id: int, elapsed_s: float) -> None:
        """Record an empirical camera transition to refine handover rankings."""
        key = (int(from_camera_id), int(to_camera_id))
        dt = max(0.1, float(elapsed_s))
        with self._lock:
            entry = self._edge_stats.get(key)
            if entry is None:
                self._edge_stats[key] = [1.0, dt]
            else:
                entry[0] += 1.0
                entry[1] = 0.75 * entry[1] + 0.25 * dt

    def _detect_outward_exit(
        self, centroid_xy: tuple[float, float], velocity_xy: tuple[float, float]
    ) -> tuple[str | None, float]:
        x, y = float(centroid_xy[0]), float(centroid_xy[1])
        vx, vy = float(velocity_xy[0]), float(velocity_xy[1])
        candidates: list[tuple[str, float]] = []
        if x >= 1.0 - self.boundary_margin and vx >= self.min_outward_speed:
            candidates.append(("right", vx))
        if x <= self.boundary_margin and vx <= -self.min_outward_speed:
            candidates.append(("left", abs(vx)))
        if y >= 1.0 - self.boundary_margin and vy >= self.min_outward_speed:
            candidates.append(("bottom", vy))
        if y <= self.boundary_margin and vy <= -self.min_outward_speed:
            candidates.append(("top", abs(vy)))
        if not candidates:
            return None, 0.0
        candidates.sort(key=lambda item: item[1], reverse=True)
        return candidates[0]

    def predict_handover(
        self,
        *,
        camera_id: int,
        centroid_xy: tuple[float, float],
        velocity_xy: tuple[float, float],
        allowed_targets: set[int] | None = None,
        tenant_id: int | None = None,
    ) -> list[PredictedHandover]:
        """Forecast probable target cameras when an object approaches an exit boundary."""
        exit_edge, outward_speed = self._detect_outward_exit(centroid_xy, velocity_xy)
        if exit_edge is None:
            return []

        cam = int(camera_id)
        topo: dict[tuple[int, ...], tuple[float, float]] = getattr(
            self.handover_manager, "_topology", {}
        )
        edges: list[tuple[int, tuple[float, float]]] = []
        for key, bounds in topo.items():
            if len(key) == 3:
                edge_tid, from_cam, to_cam = key
                if tenant_id is not None and edge_tid != int(tenant_id):
                    continue
            elif len(key) == 2:
                from_cam, to_cam = key
            else:
                continue
            if (
                from_cam == cam
                and to_cam != cam
                and (allowed_targets is None or to_cam in allowed_targets)
            ):
                edges.append((to_cam, bounds))
        if not edges:
            return []

        with self._lock:
            stats_snapshot = {k: tuple(v) for k, v in self._edge_stats.items()}

        raw_weights: list[tuple[int, float, float, float]] = []
        speed_factor = min(1.0, outward_speed / 0.25)
        for to_cam, (min_s, max_s) in edges:
            span = max(0.5, float(max_s) - float(min_s))
            cnt, _ema = stats_snapshot.get((cam, to_cam), (0.0, 0.5 * (min_s + max_s)))
            # Smooth Laplace prior + empirical frequency + tighter transit window boost
            w = (1.0 + cnt) * (1.0 / math.sqrt(span)) * (0.5 + 0.5 * speed_factor)
            raw_weights.append((to_cam, w, float(min_s), float(max_s)))

        total_w = sum(item[1] for item in raw_weights) or 1.0
        preds = [
            PredictedHandover(
                source_camera_id=cam,
                target_camera_id=to_cam,
                probability=round(w / total_w, 4),
                eta_min_s=round(min_s, 2),
                eta_max_s=round(max_s, 2),
                prewarm_window_s=round(max(2.0, min(max_s - min_s + 2.0, 20.0)), 2),
                exit_edge=exit_edge,
            )
            for to_cam, w, min_s, max_s in raw_weights
        ]
        preds.sort(key=lambda p: p.probability, reverse=True)
        return preds
