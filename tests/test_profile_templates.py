from sentinel.profiles.templates import PROFILE_TEMPLATES, ProfileTemplate
from sentinel.constants import VALID_ZONE_TYPES


def test_all_templates_present():
    expected_keys = {
        "foot_traffic", "restricted_area", "merchandise_watch",
        "parking", "property_boundary", "anti_theft", "weapons_scan",
        "queue_monitor", "smoke_fire", "license_plate", "face_recognition",
    }
    assert set(PROFILE_TEMPLATES.keys()) == expected_keys


def test_template_structure():
    for key, tmpl in PROFILE_TEMPLATES.items():
        assert isinstance(tmpl, ProfileTemplate), f"{key} is not a ProfileTemplate"
        assert tmpl.display_name, f"{key} missing display_name"
        assert tmpl.drawing_tool in ("line", "rectangle_polygon"), f"{key} invalid drawing_tool"
        assert tmpl.min_zones >= 1, f"{key} min_zones must be >= 1"
        assert tmpl.max_zones >= tmpl.min_zones, f"{key} max_zones < min_zones"
        for zt in tmpl.zone_types:
            assert zt in VALID_ZONE_TYPES, f"{key} has invalid zone_type: {zt}"


def test_foot_traffic_uses_line_tool():
    tmpl = PROFILE_TEMPLATES["foot_traffic"]
    assert tmpl.drawing_tool == "line"
    assert "entry_line" in tmpl.zone_types


def test_weapons_scan_has_extra_recipients():
    tmpl = PROFILE_TEMPLATES["weapons_scan"]
    assert tmpl.default_config["severity"] == "critical"
    assert len(tmpl.default_config["extra_recipients"]) > 0
    assert tmpl.default_config["extra_recipients"][0]["address"] == "support@horizonsvc.com"
