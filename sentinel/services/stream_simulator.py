"""Built-in Virtual Stream Simulator for zero-hardware demo & benchmark testing."""

from __future__ import annotations

import logging
import math
import time
from typing import Any

try:
    import numpy as np
except ImportError:
    np = None

logger = logging.getLogger("sentinel.services.stream_simulator")


class SyntheticSceneGenerator:
    """Generates synthetic video frames and ground-truth bounding box annotations."""

    @staticmethod
    def generate_frame(
        scenario: str,
        frame_idx: int,
        width: int = 1280,
        height: int = 720,
        include_overlay: bool = False,
    ) -> tuple[Any, list[dict[str, Any]]]:
        """
        Generate a synthetic frame with realistic moving objects and ground-truth annotations.
        Returns (frame_bgr, ground_truth_annotations).
        """
        if np is None:
            return None, []
        width = max(64, min(3840, int(width)))
        height = max(64, min(2160, int(height)))
        # Create base canvas (dark charcoal gray)
        frame = np.full((height, width, 3), 32, dtype=np.uint8)

        # Draw grid lines for perspective
        for y in range(0, height, 80):
            frame[y : y + 1, :] = [48, 48, 48]
        for x in range(0, width, 80):
            frame[:, x : x + 1] = [48, 48, 48]

        annotations: list[dict[str, Any]] = []

        if scenario == "perimeter_intrusion":
            # Walking intruder moving left-to-right
            t = (frame_idx % 200) / 200.0
            cx = int(100 + t * (width - 300))
            cy = int(height * 0.5 + 40 * math.sin(t * 8 * math.pi))
            bw, bh = 80, 180

            x_min = max(0, cx - bw // 2)
            y_min = max(0, cy - bh // 2)
            x_max = min(width - 1, cx + bw // 2)
            y_max = min(height - 1, cy + bh // 2)

            # Draw person body (blue-green silhouette)
            frame[y_min:y_max, x_min:x_max] = [60, 180, 75]

            annotations.append(
                {
                    "track_id": 101,
                    "label": "person",
                    "confidence": 0.96,
                    "bbox": [float(x_min), float(y_min), float(x_max), float(y_max)],
                    "zone": "restricted_perimeter" if cx > width // 2 else "outer_zone",
                }
            )

        elif scenario == "parking_lot_alpr":
            # Vehicle pulling into parking stall
            t = (frame_idx % 240) / 240.0
            cx = int(width * 0.2 + t * (width * 0.6))
            cy = int(height * 0.6)
            bw, bh = 260, 140

            x_min = max(0, cx - bw // 2)
            y_min = max(0, cy - bh // 2)
            x_max = min(width - 1, cx + bw // 2)
            y_max = min(height - 1, cy + bh // 2)

            # Vehicle body (dark blue)
            frame[y_min:y_max, x_min:x_max] = [180, 100, 50]

            annotations.append(
                {
                    "track_id": 202,
                    "label": "car",
                    "confidence": 0.94,
                    "bbox": [float(x_min), float(y_min), float(x_max), float(y_max)],
                    "license_plate": "NV-882-SN",
                    "zone": "parking_bay_a",
                }
            )

        elif scenario == "warehouse_forklift":
            # Forklift moving back and forth
            t = (frame_idx % 180) / 180.0
            cx = int(width * 0.7 - t * (width * 0.4))
            cy = int(height * 0.55)
            bw, bh = 220, 160

            x_min = max(0, cx - bw // 2)
            y_min = max(0, cy - bh // 2)
            x_max = min(width - 1, cx + bw // 2)
            y_max = min(height - 1, cy + bh // 2)

            # Draw forklift (yellow/amber)
            frame[y_min:y_max, x_min:x_max] = [0, 215, 255]

            annotations.append(
                {
                    "track_id": 303,
                    "label": "truck",
                    "confidence": 0.92,
                    "bbox": [float(x_min), float(y_min), float(x_max), float(y_max)],
                    "zone": "loading_dock_1",
                }
            )

        else:
            # Default retail / lobby scene: 2 moving persons
            t = (frame_idx % 150) / 150.0
            p1_x = int(150 + t * (width - 300))
            p1_y = int(height * 0.45)
            annotations.append(
                {
                    "track_id": 401,
                    "label": "person",
                    "confidence": 0.95,
                    "bbox": [float(p1_x - 40), float(p1_y - 90), float(p1_x + 40), float(p1_y + 90)],
                    "zone": "aisle_1",
                }
            )

        return frame, annotations


class VirtualStreamSimulator:
    """Manager for synthetic camera stream simulations."""

    def __init__(self, max_simulations: int = 32) -> None:
        self._active_simulations: dict[int, dict[str, Any]] = {}
        self.max_simulations = max(1, int(max_simulations))

    def start_simulation(
        self,
        camera_id: int,
        scenario: str = "perimeter_intrusion",
        fps: int = 15,
        width: int = 1280,
        height: int = 720,
    ) -> dict[str, Any]:
        """Start a virtual camera simulation."""
        if camera_id not in self._active_simulations and len(self._active_simulations) >= self.max_simulations:
            raise ValueError(f"Maximum active simulations ({self.max_simulations}) reached")
        clamped_fps = max(1, min(60, int(fps)))
        clamped_width = max(64, min(3840, int(width)))
        clamped_height = max(64, min(2160, int(height)))
        self._active_simulations[camera_id] = {
            "camera_id": camera_id,
            "scenario": scenario,
            "fps": clamped_fps,
            "width": clamped_width,
            "height": clamped_height,
            "frame_idx": 0,
            "start_time": time.time(),
            "is_active": True,
        }
        return self._active_simulations[camera_id]

    def stop_simulation(self, camera_id: int) -> bool:
        """Stop virtual camera simulation."""
        if camera_id in self._active_simulations:
            del self._active_simulations[camera_id]
            return True
        return False

    def is_active(self, camera_id: int) -> bool:
        return camera_id in self._active_simulations

    def get_frame(self, camera_id: int) -> tuple[Any, list[dict[str, Any]]]:
        """Generate the next synthetic frame and annotations for a camera."""
        sim = self._active_simulations.get(camera_id)
        if not sim:
            # Fallback one-shot frame
            return SyntheticSceneGenerator.generate_frame("perimeter_intrusion", 0)

        sim["frame_idx"] += 1
        return SyntheticSceneGenerator.generate_frame(
            scenario=sim["scenario"],
            frame_idx=sim["frame_idx"],
            width=sim["width"],
            height=sim["height"],
        )

    def list_available_scenarios(self) -> list[dict[str, str]]:
        return [
            {
                "id": "perimeter_intrusion",
                "name": "Perimeter Intrusion Detection",
                "description": "Simulates a pedestrian crossing a fenced security zone.",
            },
            {
                "id": "parking_lot_alpr",
                "name": "Parking Lot & ALPR",
                "description": "Simulates moving passenger vehicles with readable license plates.",
            },
            {
                "id": "warehouse_forklift",
                "name": "Warehouse Logistics",
                "description": "Simulates industrial forklifts and workers in loading docks.",
            },
            {
                "id": "retail_traffic",
                "name": "Retail Shopper Flow",
                "description": "Simulates multi-person browsing traffic and aisle heatmaps.",
            },
        ]


global_virtual_stream_simulator = VirtualStreamSimulator()
