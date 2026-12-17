from sentinel.constants import VALID_ZONE_TYPES


def test_valid_zone_types_contains_all_types():
    expected = {"restricted", "parking_spot", "entry_line", "merchandise",
                "checkout", "property", "exit_zone", "weapons_scan",
                "queue_zone", "smoke_fire_zone", "alpr_zone", "face_zone",
                "radar_only_privacy"}
    assert VALID_ZONE_TYPES == expected


def test_valid_zone_types_is_frozenset():
    assert isinstance(VALID_ZONE_TYPES, frozenset)
