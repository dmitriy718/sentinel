"""Multi-Camera Re-Identification (Re-ID) & Cross-Camera Trajectory Service."""

from __future__ import annotations

import logging
import math
import uuid
from datetime import datetime, timezone
from typing import Any

try:
    import numpy as np
except ImportError:
    np = None

logger = logging.getLogger("sentinel.reid")

EMBEDDING_DIM = 512


def _normalize(vector: Any) -> Any:
    """Normalize vector to unit L2 length."""
    if vector is None:
        return vector
    if np is not None and isinstance(vector, np.ndarray):
        norm = float(np.linalg.norm(vector))
        if norm < 1e-9:
            return vector
        return vector / norm
    try:
        norm = math.sqrt(sum(float(x) * float(x) for x in vector))
        if norm < 1e-9:
            return vector
        return [float(x) / norm for x in vector]
    except Exception:
        return vector


class ReIDFeatureExtractor:
    """Extracts compact, discriminative visual appearance embeddings from person/vehicle crops."""

    def __init__(self, model_name: str = "osnet_x1_0", embedding_dim: int = EMBEDDING_DIM) -> None:
        self.model_name = model_name
        self.embedding_dim = embedding_dim
        self._model = None
        self._initialized = False

    def extract(self, image: Any) -> Any:
        """Extract a normalized 512-dim feature embedding from an RGB/BGR image crop."""
        if np is None:
            return None
        if image is None or not isinstance(image, np.ndarray) or image.size == 0:
            vec = np.zeros(self.embedding_dim, dtype=np.float32)
            vec[0] = 1.0
            return vec

        try:
            if len(image.shape) == 2:
                h, w = image.shape
                c = 1
                img = image[:, :, np.newaxis]
            else:
                h, w, c = image.shape
                img = image

            features: list[float] = []

            # 1. Multi-part vertical strip spatial color distribution (Head, Torso, Legs)
            strips = 4
            strip_h = max(1, h // strips)
            for s in range(strips):
                part = img[s * strip_h : (s + 1) * strip_h, :, :]
                if part.size > 0:
                    for ch in range(c):
                        channel_data = part[:, :, ch]
                        # 8-bin histogram per channel per strip (value in [0, 255])
                        hist, _ = np.histogram(channel_data, bins=8, range=(0, 256))
                        features.extend(hist.astype(np.float32) / (part.shape[0] * part.shape[1] + 1e-6))
                        # Mean intensity and standard deviation
                        features.append(float(np.mean(channel_data)) / 255.0)
                        features.append(float(np.std(channel_data)) / 255.0)
                else:
                    features.extend([0.0] * (10 * c))

            # 2. Horizontal and vertical gradient energy
            if h >= 2 and w >= 2 and c >= 1:
                gray = np.mean(img, axis=2) if c > 1 else img[:, :, 0]
                diff_y = np.abs(np.diff(gray, axis=0))
                diff_x = np.abs(np.diff(gray, axis=1))
                features.append(float(np.mean(diff_y)) / 255.0)
                features.append(float(np.mean(diff_x)) / 255.0)
                features.append(float(np.std(diff_y)) / 255.0)
                features.append(float(np.std(diff_x)) / 255.0)
            else:
                features.extend([0.0, 0.0, 0.0, 0.0])

            # 3. Overall color means
            for ch in range(c):
                features.append(float(np.mean(img[:, :, ch])) / 255.0)

            feat_arr = np.array(features, dtype=np.float32)
            if len(feat_arr) < self.embedding_dim:
                # Deterministically project/tile to full embedding dimension
                reps = math.ceil(self.embedding_dim / len(feat_arr))
                feat_arr = np.tile(feat_arr, reps)[: self.embedding_dim]
            else:
                feat_arr = feat_arr[: self.embedding_dim]

            return _normalize(feat_arr)
        except Exception as e:
            logger.warning("Re-ID extraction fallback encountered error: %s", e)
            rng = np.random.RandomState(42)
            return _normalize(rng.randn(self.embedding_dim).astype(np.float32))

    def extract_batch(self, images: list[Any]) -> Any:
        """Batch extraction of Re-ID feature embeddings."""
        if np is None:
            return None
        if not images:
            return np.empty((0, self.embedding_dim), dtype=np.float32)
        return np.stack([self.extract(img) for img in images], axis=0)

    @staticmethod
    def cosine_similarity(vec_a: Any, vec_b: Any) -> float:
        """Compute cosine similarity between two feature vectors in [-1.0, 1.0]."""
        if vec_a is None or vec_b is None:
            return 0.0
        if np is not None and isinstance(vec_a, np.ndarray) and isinstance(vec_b, np.ndarray):
            norm_a = float(np.linalg.norm(vec_a))
            norm_b = float(np.linalg.norm(vec_b))
            if norm_a < 1e-9 or norm_b < 1e-9:
                return 0.0
            return float(np.dot(vec_a, vec_b) / (norm_a * norm_b))
        try:
            min_len = min(len(vec_a), len(vec_b))
            if min_len == 0:
                return 0.0
            dot = sum(float(a) * float(b) for a, b in zip(vec_a[:min_len], vec_b[:min_len]))
            sum_a = sum(float(a) * float(a) for a in vec_a[:min_len])
            sum_b = sum(float(b) * float(b) for b in vec_b[:min_len])
            if sum_a < 1e-9 or sum_b < 1e-9:
                return 0.0
            return float(dot / (math.sqrt(sum_a) * math.sqrt(sum_b)))
        except Exception:
            return 0.0


class CrossCameraHandoverManager:
    """Evaluates spatial-temporal camera topology constraints for target handovers."""

    def __init__(self) -> None:
        # (from_cam_id, to_cam_id) -> (min_transit_sec, max_transit_sec)
        self._topology: dict[tuple[int, int], tuple[float, float]] = {}

    def set_topology_edge(
        self,
        from_camera_id: int,
        to_camera_id: int,
        min_transit_seconds: float = 0.0,
        max_transit_seconds: float = 300.0,
    ) -> None:
        """Define topological adjacency and expected transit window between two cameras."""
        self._topology[(from_camera_id, to_camera_id)] = (
            min_transit_seconds,
            max_transit_seconds,
        )

    def remove_topology_edge(self, from_camera_id: int, to_camera_id: int) -> None:
        """Remove topological adjacency edge."""
        self._topology.pop((from_camera_id, to_camera_id), None)

    def evaluate_transit(
        self, from_camera_id: int, to_camera_id: int, delta_seconds: float
    ) -> tuple[bool, float]:
        """
        Evaluate if a transition between two cameras within delta_seconds is plausible.
        Returns: (is_plausible, spatial_temporal_confidence_factor [0.0 - 1.0]).
        """
        if from_camera_id == to_camera_id:
            # Same camera re-entry
            return True, 1.0

        edge = self._topology.get((from_camera_id, to_camera_id))
        if edge is None:
            # No explicit constraint configured; allow with mild time-decay factor
            decay = max(0.2, 1.0 - (delta_seconds / 600.0))
            return True, decay

        min_sec, max_sec = edge
        if delta_seconds < min_sec:
            # Physically impossible transition (too fast)
            return False, 0.0
        if delta_seconds > max_sec:
            # Transition expired beyond handover horizon
            return False, 0.0

        # Transit within optimal window
        span = max_sec - min_sec
        mid = min_sec + span / 2.0
        factor = 1.0 - abs(delta_seconds - mid) / (span + 1e-6)
        return True, float(max(0.5, factor))


class ActiveTrackRecord:
    """In-memory active global track representation."""

    def __init__(
        self,
        global_id: str,
        tenant_id: int,
        label: str,
        camera_id: int,
        feature_vector: np.ndarray,
        first_seen_at: datetime,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.global_id = global_id
        self.tenant_id = tenant_id
        self.label = label
        self.first_seen_camera_id = camera_id
        self.first_seen_at = first_seen_at
        self.last_seen_camera_id = camera_id
        self.last_seen_at = first_seen_at
        self.feature_vector = feature_vector
        self.total_sightings = 1
        self.status = "active"
        self.metadata = metadata or {}
        # Trajectory list: [{"camera_id": int, "timestamp": str, "similarity": float, "bbox": list}]
        self.trajectory: list[dict[str, Any]] = [
            {
                "camera_id": camera_id,
                "timestamp": first_seen_at.isoformat(),
                "similarity": 1.0,
                "transit_seconds": 0.0,
                "metadata": metadata or {},
            }
        ]


class CrossCameraTracker:
    """
    Facility-wide multi-camera tracking engine.
    Matches incoming detections across cameras using visual Re-ID appearance and camera topology.
    """

    def __init__(
        self,
        appearance_threshold: float = 0.70,
        max_transit_window_seconds: float = 600.0,
        feature_momentum: float = 0.25,
    ) -> None:
        self.appearance_threshold = appearance_threshold
        self.max_transit_window_seconds = max_transit_window_seconds
        self.feature_momentum = feature_momentum
        self.extractor = ReIDFeatureExtractor()
        self.handover_manager = CrossCameraHandoverManager()
        from sentinel.services.crosscam_predictor import CrossCamPredictor

        self.predictor = CrossCamPredictor(self.handover_manager)
        # active_tracks: tenant_id -> {global_id: ActiveTrackRecord}
        self._active_tracks: dict[int, dict[str, ActiveTrackRecord]] = {}

    def get_active_tracks(self, tenant_id: int) -> list[ActiveTrackRecord]:
        """List active global tracks for a tenant."""
        return list(self._active_tracks.get(tenant_id, {}).values())

    def get_track_by_id(self, tenant_id: int, global_id: str) -> ActiveTrackRecord | None:
        """Get track by global ID."""
        return self._active_tracks.get(tenant_id, {}).get(global_id)

    def process_detection(
        self,
        tenant_id: int,
        camera_id: int,
        label: str,
        image_crop: np.ndarray | None,
        timestamp: datetime | None = None,
        feature_vector: np.ndarray | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> tuple[ActiveTrackRecord, bool, float]:
        """
        Ingest a detection from a camera.
        Returns: (ActiveTrackRecord, is_new_track, match_similarity_score).
        """
        if timestamp is None:
            timestamp = datetime.now(timezone.utc)

        if feature_vector is None:
            feature_vector = self.extractor.extract(image_crop)
        else:
            feature_vector = _normalize(feature_vector)

        tenant_tracks = self._active_tracks.setdefault(tenant_id, {})

        best_track: ActiveTrackRecord | None = None
        best_score: float = -1.0
        best_handover = False
        transit_sec = 0.0

        # Scan active candidate tracks for this tenant and class label
        for track in tenant_tracks.values():
            if track.label != label:
                continue

            delta_sec = (timestamp - track.last_seen_at).total_seconds()
            if delta_sec < 0 or delta_sec > self.max_transit_window_seconds:
                continue

            # Evaluate spatial-temporal topology
            is_plausible, topo_factor = self.handover_manager.evaluate_transit(
                track.last_seen_camera_id, camera_id, delta_sec
            )
            if not is_plausible:
                continue

            # Visual cosine similarity
            app_sim = ReIDFeatureExtractor.cosine_similarity(
                feature_vector, track.feature_vector
            )
            # Weighted multi-modal score
            combined_score = app_sim * topo_factor

            if combined_score > best_score and app_sim >= self.appearance_threshold:
                best_score = combined_score
                best_track = track
                best_handover = track.last_seen_camera_id != camera_id
                transit_sec = delta_sec

        if best_track is not None:
            # Matched existing global track
            if best_handover:
                self.predictor.observe_handover(
                    best_track.last_seen_camera_id, camera_id, transit_sec
                )
            best_track.total_sightings += 1
            best_track.last_seen_camera_id = camera_id
            best_track.last_seen_at = timestamp
            # Update prototype embedding with exponential moving average
            if np is not None and isinstance(best_track.feature_vector, np.ndarray) and isinstance(feature_vector, np.ndarray):
                updated_feat = (
                    (1.0 - self.feature_momentum) * best_track.feature_vector
                    + self.feature_momentum * feature_vector
                )
            else:
                m = self.feature_momentum
                updated_feat = [
                    (1.0 - m) * float(a) + m * float(b)
                    for a, b in zip(best_track.feature_vector, feature_vector)
                ]
            best_track.feature_vector = _normalize(updated_feat)

            # Record trajectory waypoint
            best_track.trajectory.append(
                {
                    "camera_id": camera_id,
                    "timestamp": timestamp.isoformat(),
                    "similarity": float(best_score),
                    "transit_seconds": float(transit_sec),
                    "is_handover": best_handover,
                    "metadata": metadata or {},
                }
            )
            return best_track, False, float(best_score)

        # Create new global track
        global_id = f"glob_{uuid.uuid4().hex[:12]}"
        new_track = ActiveTrackRecord(
            global_id=global_id,
            tenant_id=tenant_id,
            label=label,
            camera_id=camera_id,
            feature_vector=feature_vector,
            first_seen_at=timestamp,
            metadata=metadata,
        )
        tenant_tracks[global_id] = new_track
        return new_track, True, 1.0

    def match_feature(
        self,
        tenant_id: int,
        query_vector: np.ndarray,
        label: str | None = None,
        top_k: int = 5,
    ) -> list[dict[str, Any]]:
        """Find the most visually similar global tracks for an input query feature vector."""
        query_vector = _normalize(query_vector)
        tenant_tracks = self._active_tracks.get(tenant_id, {})

        matches = []
        for track in tenant_tracks.values():
            if label and track.label != label:
                continue

            sim = ReIDFeatureExtractor.cosine_similarity(query_vector, track.feature_vector)
            matches.append(
                {
                    "global_id": track.global_id,
                    "label": track.label,
                    "similarity": float(sim),
                    "first_seen_camera_id": track.first_seen_camera_id,
                    "first_seen_at": track.first_seen_at.isoformat(),
                    "last_seen_camera_id": track.last_seen_camera_id,
                    "last_seen_at": track.last_seen_at.isoformat(),
                    "total_sightings": track.total_sightings,
                    "trajectory_length": len(track.trajectory),
                }
            )

        matches.sort(key=lambda x: x["similarity"], reverse=True)
        return matches[:top_k]


# Singleton instance for live cross-camera tracking
global_cross_camera_tracker = CrossCameraTracker()
