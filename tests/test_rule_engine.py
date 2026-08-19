"""Unit tests for Multi-Condition Visual Zone Logic & Boolean Rule Engine."""

from sentinel.inference.rule_engine import (
    SceneFrameState,
    SceneTrack,
    VisualRuleEvaluator,
)


def test_compound_boolean_rule_evaluation():
    evaluator = VisualRuleEvaluator()

    # Rule: IF in Zone A AND loiters > 30s AND no vehicle in Zone B
    rule_ast = {
        "type": "AND",
        "children": [
            {"type": "zone_presence", "zone": "Zone A", "class_name": "person"},
            {"type": "loiter", "zone": "Zone A", "class_name": "person", "min_seconds": 30.0},
            {"type": "zone_absence", "zone": "Zone B", "class_name": "vehicle"},
        ],
    }

    # Case 1: Person in Zone A with 35s dwell time, NO vehicle in Zone B -> TRIGGERED
    state_pass = SceneFrameState(
        camera_id=1,
        tracks=[
            SceneTrack(
                track_id=101,
                class_name="person",
                bbox=[50, 50, 150, 250],
                dwell_time_seconds=35.0,
                current_zones=["Zone A"],
            ),
        ],
    )
    res_pass = evaluator.evaluate(rule_ast, state_pass, "Loitering Infiltrator Rule")
    assert res_pass.triggered is True
    assert 101 in res_pass.matching_track_ids
    assert len(res_pass.activated_conditions) >= 2

    # Case 2: Person in Zone A with only 10s dwell time -> NOT TRIGGERED
    state_fail_dwell = SceneFrameState(
        camera_id=1,
        tracks=[
            SceneTrack(
                track_id=102,
                class_name="person",
                bbox=[50, 50, 150, 250],
                dwell_time_seconds=10.0,
                current_zones=["Zone A"],
            ),
        ],
    )
    res_fail_dwell = evaluator.evaluate(rule_ast, state_fail_dwell)
    assert res_fail_dwell.triggered is False

    # Case 3: Person in Zone A with 40s dwell time, BUT vehicle is present in Zone B -> NOT TRIGGERED (absence condition fails)
    state_fail_absence = SceneFrameState(
        camera_id=1,
        tracks=[
            SceneTrack(
                track_id=103,
                class_name="person",
                bbox=[50, 50, 150, 250],
                dwell_time_seconds=40.0,
                current_zones=["Zone A"],
            ),
            SceneTrack(
                track_id=201,
                class_name="vehicle",
                bbox=[400, 400, 600, 550],
                current_zones=["Zone B"],
            ),
        ],
    )
    res_fail_absence = evaluator.evaluate(rule_ast, state_fail_absence)
    assert res_fail_absence.triggered is False


def test_occupancy_speed_and_threshold_operators():
    evaluator = VisualRuleEvaluator()

    # Rule: Threshold 2 of 3 (Occupancy >= 2, Speed >= 60, OR Tripwire crossed)
    rule_ast = {
        "type": "THRESHOLD",
        "min_count": 2,
        "children": [
            {"type": "occupancy_count", "zone": "Loading Dock", "operator": ">=", "count": 2},
            {"type": "speed_threshold", "min_speed": 60.0},
            {"type": "tripwire_crossing", "tripwire_id": "Gate_Line"},
        ],
    }

    state = SceneFrameState(
        camera_id=2,
        tracks=[
            SceneTrack(
                track_id=1,
                class_name="truck",
                bbox=[0, 0, 100, 100],
                speed=75.0,  # Speed passes
                current_zones=["Loading Dock"],
            ),
            SceneTrack(
                track_id=2,
                class_name="truck",
                bbox=[150, 150, 250, 250],
                speed=20.0,
                current_zones=["Loading Dock"],  # Occupancy passes (2 trucks)
            ),
        ],
    )

    res = evaluator.evaluate(rule_ast, state, "Fleet Alert")
    assert res.triggered is True
    assert len(res.matching_track_ids) >= 1
