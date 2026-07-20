"""Tests for centroid tracker."""

from sentinel.inference.tracker import CentroidTracker, _iou


def test_iou_identical_boxes():
    assert _iou((0, 0, 10, 10), (0, 0, 10, 10)) == 1.0


def test_iou_no_overlap():
    assert _iou((0, 0, 5, 5), (10, 10, 15, 15)) == 0.0


def test_iou_partial_overlap():
    iou = _iou((0, 0, 10, 10), (5, 5, 15, 15))
    assert 0.1 < iou < 0.2  # 25/175 ≈ 0.143


def test_tracker_creates_new_tracks():
    tracker = CentroidTracker()
    detections = [
        {"cx": 0.5, "cy": 0.5, "x1": 40, "y1": 40, "x2": 60, "y2": 60, "class_name": "person", "confidence": 0.9},
    ]
    tracks = tracker.update(detections)
    assert len(tracks) == 1
    assert tracks[0].track_id == 1
    assert tracks[0].class_name == "person"


def test_tracker_maintains_track_across_frames():
    tracker = CentroidTracker(iou_threshold=0.1)
    # Frame 1: person at (50, 50)
    tracks = tracker.update([
        {"cx": 0.5, "cy": 0.5, "x1": 40, "y1": 40, "x2": 60, "y2": 60, "class_name": "person", "confidence": 0.9},
    ])
    first_id = tracks[0].track_id

    # Frame 2: person moves slightly
    tracks = tracker.update([
        {"cx": 0.52, "cy": 0.52, "x1": 42, "y1": 42, "x2": 62, "y2": 62, "class_name": "person", "confidence": 0.9},
    ])
    assert len(tracks) == 1
    assert tracks[0].track_id == first_id  # Same track ID


def test_tracker_creates_new_track_for_new_object():
    tracker = CentroidTracker()
    # Frame 1: one person
    tracker.update([
        {"cx": 0.2, "cy": 0.5, "x1": 10, "y1": 40, "x2": 30, "y2": 60, "class_name": "person", "confidence": 0.9},
    ])
    # Frame 2: second person appears far away
    tracks = tracker.update([
        {"cx": 0.2, "cy": 0.5, "x1": 10, "y1": 40, "x2": 30, "y2": 60, "class_name": "person", "confidence": 0.9},
        {"cx": 0.8, "cy": 0.5, "x1": 70, "y1": 40, "x2": 90, "y2": 60, "class_name": "person", "confidence": 0.8},
    ])
    assert len(tracks) == 2


def test_track_has_position_history():
    tracker = CentroidTracker(iou_threshold=0.1)
    tracker.update([
        {"cx": 0.3, "cy": 0.5, "x1": 20, "y1": 40, "x2": 40, "y2": 60, "class_name": "person", "confidence": 0.9},
    ])
    tracks = tracker.update([
        {"cx": 0.35, "cy": 0.5, "x1": 25, "y1": 40, "x2": 45, "y2": 60, "class_name": "person", "confidence": 0.9},
    ])
    assert len(tracks[0].positions) == 2
    assert tracks[0].prev_centroid is not None


def test_tracker_never_relabels_a_track_to_a_different_class():
    tracker = CentroidTracker(iou_threshold=0.1)
    first = tracker.update([
        {"cx": 0.5, "cy": 0.5, "x1": 40, "y1": 40, "x2": 60, "y2": 60, "class_name": "person", "confidence": 0.9},
    ])
    person_id = first[0].track_id
    tracks = tracker.update([
        {"cx": 0.5, "cy": 0.5, "x1": 40, "y1": 40, "x2": 60, "y2": 60, "class_name": "car", "confidence": 0.9},
    ])
    assert tracker.tracks[person_id].class_name == "person"
    assert any(track.class_name == "car" for track in tracks)
