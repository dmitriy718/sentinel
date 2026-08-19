"""Unit tests for Multi-Camera Re-Identification (Re-ID) service."""

from datetime import datetime, timedelta, timezone
import numpy as np

from sentinel.services.reid import (
    CrossCameraHandoverManager,
    CrossCameraTracker,
    ReIDFeatureExtractor,
)


def test_reid_feature_extractor():
    extractor = ReIDFeatureExtractor()
    img1 = np.full((128, 64, 3), 200, dtype=np.uint8)
    img2 = np.full((128, 64, 3), 200, dtype=np.uint8)
    img3 = np.full((128, 64, 3), 20, dtype=np.uint8)

    feat1 = extractor.extract(img1)
    feat2 = extractor.extract(img2)
    feat3 = extractor.extract(img3)

    assert feat1.shape == (512,)
    assert np.isclose(np.linalg.norm(feat1), 1.0, atol=1e-3)
    assert np.isclose(np.linalg.norm(feat2), 1.0, atol=1e-3)

    # Identical crops should have similarity ~1.0
    sim_same = ReIDFeatureExtractor.cosine_similarity(feat1, feat2)
    assert sim_same > 0.99

    # Distinct crops should have lower similarity
    sim_diff = ReIDFeatureExtractor.cosine_similarity(feat1, feat3)
    assert sim_diff < sim_same


def test_reid_empty_and_batch_extraction():
    extractor = ReIDFeatureExtractor()
    feat_empty = extractor.extract(None)
    assert feat_empty.shape == (512,)
    assert np.isclose(np.linalg.norm(feat_empty), 1.0)

    imgs = [
        np.zeros((64, 32, 3), dtype=np.uint8),
        np.ones((64, 32, 3), dtype=np.uint8) * 128,
    ]
    batch = extractor.extract_batch(imgs)
    assert batch.shape == (2, 512)


def test_handover_manager_topology():
    manager = CrossCameraHandoverManager()
    manager.set_topology_edge(from_camera_id=1, to_camera_id=2, min_transit_seconds=5.0, max_transit_seconds=60.0)

    # Within valid window (20 sec)
    ok, score = manager.evaluate_transit(1, 2, delta_seconds=20.0)
    assert ok is True
    assert score > 0.5

    # Too fast (physically impossible)
    too_fast, _ = manager.evaluate_transit(1, 2, delta_seconds=1.0)
    assert too_fast is False

    # Too slow (expired window)
    too_slow, _ = manager.evaluate_transit(1, 2, delta_seconds=120.0)
    assert too_slow is False

    # Same camera
    same_ok, same_score = manager.evaluate_transit(1, 1, delta_seconds=10.0)
    assert same_ok is True
    assert same_score == 1.0


def test_cross_camera_tracker_lifecycle():
    tracker = CrossCameraTracker(appearance_threshold=0.7)
    tenant_id = 99
    cam_a = 101
    cam_b = 102

    tracker.handover_manager.set_topology_edge(cam_a, cam_b, min_transit_seconds=2.0, max_transit_seconds=120.0)

    now = datetime.now(timezone.utc)
    extractor = ReIDFeatureExtractor()
    target_img = np.full((128, 64, 3), 180, dtype=np.uint8)
    different_img = np.full((128, 64, 3), 10, dtype=np.uint8)

    # 1. Initial detection at Camera A
    track_1, is_new, score = tracker.process_detection(
        tenant_id=tenant_id,
        camera_id=cam_a,
        label="person",
        image_crop=target_img,
        timestamp=now,
    )
    assert is_new is True
    assert track_1.total_sightings == 1
    assert track_1.first_seen_camera_id == cam_a
    assert len(track_1.trajectory) == 1

    # 2. Re-appearance at Camera B 15 seconds later (Handover)
    handover_time = now + timedelta(seconds=15)
    track_2, is_new_2, score_2 = tracker.process_detection(
        tenant_id=tenant_id,
        camera_id=cam_b,
        label="person",
        image_crop=target_img,
        timestamp=handover_time,
    )
    assert is_new_2 is False
    assert track_2.global_id == track_1.global_id
    assert track_2.total_sightings == 2
    assert track_2.last_seen_camera_id == cam_b
    assert len(track_2.trajectory) == 2
    assert track_2.trajectory[-1]["is_handover"] is True

    # 3. Detection of different person at Camera B creates new track
    track_3, is_new_3, _ = tracker.process_detection(
        tenant_id=tenant_id,
        camera_id=cam_b,
        label="person",
        image_crop=different_img,
        timestamp=handover_time,
    )
    assert is_new_3 is True
    assert track_3.global_id != track_1.global_id

    # 4. Match feature vector against active tracks
    target_feat = extractor.extract(target_img)
    matches = tracker.match_feature(tenant_id=tenant_id, query_vector=target_feat, label="person")
    assert len(matches) >= 1
    assert matches[0]["global_id"] == track_1.global_id
    assert matches[0]["similarity"] > 0.95
