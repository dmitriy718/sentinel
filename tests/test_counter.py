"""Tests for people counter — line crossing with track deduplication."""

from sentinel.inference.counter import PeopleCounter
from sentinel.inference.tracker import Track


def _make_track(track_id: int, positions: list[tuple[float, float]]) -> Track:
    """Helper to create a track with position history."""
    track = Track(track_id=track_id, class_name="person")
    for cx, cy in positions:
        track.update(cx, cy, (cx - 0.05, cy - 0.05, cx + 0.05, cy + 0.05), "person")
    return track


def test_person_enters():
    """Person crossing entry line from top to bottom = 'in'."""
    counter = PeopleCounter()
    entry_lines = [{"id": 1, "polygon": [[0.0, 0.5], [1.0, 0.5]]}]

    # Track moves from y=0.3 to y=0.7 (crosses line at y=0.5)
    track = _make_track(1, [(0.5, 0.3), (0.5, 0.7)])
    events = counter.process_tracks([track], entry_lines)

    assert len(events) == 1
    assert events[0]["direction"] == "in"
    assert counter.entered_today == 1
    assert counter.currently_inside == 1


def test_person_exits():
    """Person crossing entry line from bottom to top = 'out'."""
    counter = PeopleCounter()
    entry_lines = [{"id": 1, "polygon": [[0.0, 0.5], [1.0, 0.5]]}]

    track = _make_track(1, [(0.5, 0.7), (0.5, 0.3)])
    events = counter.process_tracks([track], entry_lines)

    assert len(events) == 1
    assert events[0]["direction"] == "out"
    assert counter.exited_today == 1
    assert counter.currently_inside == 0


def test_no_double_counting():
    """Same track crossing same line is counted only once."""
    counter = PeopleCounter()
    entry_lines = [{"id": 1, "polygon": [[0.0, 0.5], [1.0, 0.5]]}]

    track = _make_track(1, [(0.5, 0.3), (0.5, 0.7)])
    counter.process_tracks([track], entry_lines)

    # Same track, still past the line
    track.update(0.5, 0.8, (0.45, 0.75, 0.55, 0.85), "person")
    events = counter.process_tracks([track], entry_lines)

    assert len(events) == 0  # Not counted again
    assert counter.entered_today == 1


def test_different_tracks_counted_separately():
    """Two different people entering are counted separately."""
    counter = PeopleCounter()
    entry_lines = [{"id": 1, "polygon": [[0.0, 0.5], [1.0, 0.5]]}]

    track1 = _make_track(1, [(0.3, 0.3), (0.3, 0.7)])
    track2 = _make_track(2, [(0.7, 0.3), (0.7, 0.7)])

    events = counter.process_tracks([track1, track2], entry_lines)

    assert len(events) == 2
    assert counter.entered_today == 2
    assert counter.currently_inside == 2


def test_non_person_not_counted():
    """Cars and other objects don't count as people."""
    counter = PeopleCounter()
    entry_lines = [{"id": 1, "polygon": [[0.0, 0.5], [1.0, 0.5]]}]

    track = Track(track_id=1, class_name="car")
    track.update(0.5, 0.3, (0.45, 0.25, 0.55, 0.35), "car")
    track.update(0.5, 0.7, (0.45, 0.65, 0.55, 0.75), "car")

    events = counter.process_tracks([track], entry_lines)

    assert len(events) == 0
    assert counter.entered_today == 0


def test_no_crossing_no_count():
    """Track that doesn't cross the line is not counted."""
    counter = PeopleCounter()
    entry_lines = [{"id": 1, "polygon": [[0.0, 0.5], [1.0, 0.5]]}]

    # Stays on one side of the line
    track = _make_track(1, [(0.5, 0.2), (0.5, 0.3)])
    events = counter.process_tracks([track], entry_lines)

    assert len(events) == 0


def test_get_counts():
    counter = PeopleCounter()
    entry_lines = [{"id": 1, "polygon": [[0.0, 0.5], [1.0, 0.5]]}]

    track = _make_track(1, [(0.5, 0.3), (0.5, 0.7)])
    counter.process_tracks([track], entry_lines)

    counts = counter.get_counts()
    assert counts == {
        "entered_today": 1,
        "exited_today": 0,
        "currently_inside": 1,
    }
