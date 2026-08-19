"""Unit tests for Virtual Stream Simulator & Synthetic Scene Generation."""

import numpy as np

from sentinel.services.stream_simulator import (
    SyntheticSceneGenerator,
    VirtualStreamSimulator,
)


def test_synthetic_scene_scenarios():
    scenarios = ["perimeter_intrusion", "parking_lot_alpr", "warehouse_forklift", "retail_traffic"]

    for sc in scenarios:
        frame, annotations = SyntheticSceneGenerator.generate_frame(
            scenario=sc,
            frame_idx=10,
            width=640,
            height=360,
        )

        assert isinstance(frame, np.ndarray)
        assert frame.shape == (360, 640, 3)
        assert frame.dtype == np.uint8
        assert len(annotations) >= 1
        assert "bbox" in annotations[0]
        assert len(annotations[0]["bbox"]) == 4


def test_virtual_stream_simulator_lifecycle():
    sim = VirtualStreamSimulator()

    # Start simulation on camera 5
    started = sim.start_simulation(camera_id=5, scenario="perimeter_intrusion", fps=30)
    assert started["is_active"] is True
    assert sim.is_active(5) is True

    # Advance frames
    frame1, ann1 = sim.get_frame(5)
    frame2, ann2 = sim.get_frame(5)

    assert frame1.shape == (720, 1280, 3)
    assert frame2.shape == (720, 1280, 3)

    # Stop simulation
    stopped = sim.stop_simulation(5)
    assert stopped is True
    assert sim.is_active(5) is False
