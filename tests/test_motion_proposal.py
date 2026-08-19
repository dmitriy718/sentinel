"""Unit tests for Adaptive Frame Sampling and Low-Res Motion Proposal Engine."""

import numpy as np

from sentinel.inference.motion_proposal import (
    AdaptiveMotionProposalEngine,
)
from sentinel.models.motion_proposal import MotionProposalConfig


def test_motion_proposal_lifecycle():
    engine = AdaptiveMotionProposalEngine()
    config = MotionProposalConfig(
        camera_id=1,
        motion_energy_threshold=0.02,
        min_motion_area_pixels=3,
        force_keyframe_interval_sec=4.0,
    )

    # 1. Initial baseline frame (bootstrap)
    frame1 = np.zeros((360, 640, 3), dtype=np.uint8)
    res1 = engine.process_frame(camera_id=1, frame=frame1, config=config, timestamp=100.0)
    assert res1.skip_inference is False
    assert res1.is_forced_keyframe is True

    # 2. Identical static frame (should skip deep inference)
    frame2 = np.zeros((360, 640, 3), dtype=np.uint8)
    res2 = engine.process_frame(camera_id=1, frame=frame2, config=config, timestamp=100.1)
    assert res2.skip_inference is True
    assert res2.motion_energy == 0.0

    # 3. Active motion frame: Draw a large bright moving rectangle in center
    frame3 = np.zeros((360, 640, 3), dtype=np.uint8)
    frame3[100:260, 200:440] = 255
    res3 = engine.process_frame(camera_id=1, frame=frame3, config=config, timestamp=100.2)
    assert res3.skip_inference is False
    assert res3.motion_energy > 0.05
    assert len(res3.proposal_bboxes) > 0
    # Check proposal bbox is roughly in the center
    bbox = res3.proposal_bboxes[0]
    assert 0.15 <= bbox[0] <= 0.40  # xmin
    assert 0.15 <= bbox[1] <= 0.40  # ymin

    # 4. Forced keyframe timeout: Static frame after 5 seconds
    frame4 = frame3.copy()  # No change from frame3
    res4 = engine.process_frame(camera_id=1, frame=frame4, config=config, timestamp=106.0)
    assert res4.is_forced_keyframe is True
    assert res4.skip_inference is False

    # 5. Check compute savings metrics
    metrics = engine.get_camera_metrics(1)
    assert metrics["total_frames_processed"] == 4
    assert metrics["total_frames_skipped"] == 1
    assert metrics["compute_saved_pct"] == 25.0
