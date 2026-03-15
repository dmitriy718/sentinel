"""Tests for parking lot intelligence."""

from sentinel.inference.parking import ParkingManager
from sentinel.inference.tracker import Track


def _make_vehicle(track_id: int, cx: float, cy: float) -> Track:
    track = Track(track_id=track_id, class_name="car")
    track.update(cx, cy, (cx - 0.05, cy - 0.05, cx + 0.05, cy + 0.05), "car")
    return track


def _make_person(track_id: int, positions: list[tuple[float, float]]) -> Track:
    track = Track(track_id=track_id, class_name="person")
    for cx, cy in positions:
        track.update(cx, cy, (cx - 0.02, cy - 0.02, cx + 0.02, cy + 0.02), "person")
    return track


def test_configure_spots():
    mgr = ParkingManager()
    zones = [
        {"id": 1, "zone_type": "parking_spot", "polygon": [[0.0, 0.0], [0.2, 0.0], [0.2, 0.2], [0.0, 0.2]]},
        {"id": 2, "zone_type": "parking_spot", "polygon": [[0.3, 0.0], [0.5, 0.0], [0.5, 0.2], [0.3, 0.2]]},
        {"id": 3, "zone_type": "entry_line", "polygon": [[0.0, 0.5], [1.0, 0.5]]},  # not a parking spot
    ]
    mgr.configure_spots(zones)
    assert len(mgr.spots) == 2
    assert 1 in mgr.spots
    assert 2 in mgr.spots


def test_vehicle_occupies_spot():
    mgr = ParkingManager()
    mgr.configure_spots([
        {"id": 1, "zone_type": "parking_spot", "polygon": [[0.0, 0.0], [0.3, 0.0], [0.3, 0.3], [0.0, 0.3]]},
    ])

    vehicle = _make_vehicle(1, 0.15, 0.15)  # Inside the spot
    events = mgr.update([vehicle])

    assert len(events) == 1
    assert events[0]["event"] == "vehicle_arrived"
    assert mgr.spots[1].is_occupied is True


def test_vehicle_leaves_spot():
    mgr = ParkingManager()
    mgr.configure_spots([
        {"id": 1, "zone_type": "parking_spot", "polygon": [[0.0, 0.0], [0.3, 0.0], [0.3, 0.3], [0.0, 0.3]]},
    ])

    # Vehicle arrives
    vehicle = _make_vehicle(1, 0.15, 0.15)
    mgr.update([vehicle])
    assert mgr.spots[1].is_occupied is True

    # Vehicle leaves (no tracks in spot)
    events = mgr.update([])
    assert any(e["event"] == "vehicle_left" for e in events)
    assert mgr.spots[1].is_occupied is False


def test_person_verification():
    mgr = ParkingManager()
    mgr.configure_spots([
        {"id": 1, "zone_type": "parking_spot", "polygon": [[0.0, 0.0], [0.3, 0.0], [0.3, 0.3], [0.0, 0.3]]},
    ])

    # Vehicle in spot
    vehicle = _make_vehicle(10, 0.15, 0.15)
    mgr.update([vehicle])

    # Person appears IN the spot (near vehicle)
    person = _make_person(20, [(0.15, 0.15)])
    mgr.update([vehicle, person])

    # Person moves AWAY from spot
    person.update(0.5, 0.5, (0.48, 0.48, 0.52, 0.52), "person")
    events = mgr.update([vehicle, person])

    assert any(e["event"] == "person_verified" for e in events)
    assert mgr.spots[1].person_verified is True


def test_unverified_status():
    mgr = ParkingManager(verification_timeout_s=0.0)  # immediate timeout
    mgr.configure_spots([
        {"id": 1, "zone_type": "parking_spot", "polygon": [[0.0, 0.0], [0.3, 0.0], [0.3, 0.3], [0.0, 0.3]]},
    ])

    vehicle = _make_vehicle(1, 0.15, 0.15)
    mgr.update([vehicle])

    status = mgr.get_status()
    assert len(status) == 1
    assert status[0]["status"] == "unverified"


def test_summary_counts():
    mgr = ParkingManager()
    mgr.configure_spots([
        {"id": 1, "zone_type": "parking_spot", "polygon": [[0.0, 0.0], [0.2, 0.0], [0.2, 0.2], [0.0, 0.2]]},
        {"id": 2, "zone_type": "parking_spot", "polygon": [[0.3, 0.0], [0.5, 0.0], [0.5, 0.2], [0.3, 0.2]]},
        {"id": 3, "zone_type": "parking_spot", "polygon": [[0.6, 0.0], [0.8, 0.0], [0.8, 0.2], [0.6, 0.2]]},
    ])

    # One vehicle in spot 1
    vehicle = _make_vehicle(1, 0.1, 0.1)
    mgr.update([vehicle])

    summary = mgr.get_summary()
    assert summary["total_spots"] == 3
    assert summary["occupied"] == 1
    assert summary["available"] == 2


def test_empty_lot():
    mgr = ParkingManager()
    mgr.configure_spots([
        {"id": 1, "zone_type": "parking_spot", "polygon": [[0.0, 0.0], [0.3, 0.0], [0.3, 0.3], [0.0, 0.3]]},
    ])

    status = mgr.get_status()
    assert status[0]["status"] == "empty"
    assert status[0]["is_occupied"] is False
