"""Built-in camera profile templates for zone detection modes."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ProfileTemplate:
    display_name: str
    description: str
    drawing_tool: str  # "line" or "rectangle_polygon"
    zone_types: list[str]
    min_zones: int
    max_zones: int
    default_config: dict = field(default_factory=dict)
    drawing_instructions: str = ""


PROFILE_TEMPLATES: dict[str, ProfileTemplate] = {
    "foot_traffic": ProfileTemplate(
        display_name="Foot Traffic",
        description="Count people entering and exiting through doorways.",
        drawing_tool="line",
        zone_types=["entry_line"],
        min_zones=1,
        max_zones=4,
        default_config={"severity": "info", "summary_interval_hours": 1},
        drawing_instructions="Tap two points across the doorway to create a counting line.",
    ),
    "restricted_area": ProfileTemplate(
        display_name="Restricted Area",
        description="Get alerted when anyone enters a restricted zone.",
        drawing_tool="rectangle_polygon",
        zone_types=["restricted"],
        min_zones=1,
        max_zones=3,
        default_config={"severity": "high"},
        drawing_instructions="Draw a rectangle over the restricted area. Use Advanced mode for irregular shapes.",
    ),
    "merchandise_watch": ProfileTemplate(
        display_name="Merchandise Watch",
        description="Monitor areas for loitering near high-value merchandise.",
        drawing_tool="rectangle_polygon",
        zone_types=["merchandise"],
        min_zones=1,
        max_zones=5,
        default_config={"severity": "medium", "loiter_threshold_s": 30},
        drawing_instructions="Outline the merchandise display area you want to monitor.",
    ),
    "parking": ProfileTemplate(
        display_name="Parking",
        description="Track parking spot occupancy in real time.",
        drawing_tool="rectangle_polygon",
        zone_types=["parking_spot"],
        min_zones=1,
        max_zones=50,
        default_config={"severity": "low"},
        drawing_instructions="Draw a rectangle over each parking spot.",
    ),
    "property_boundary": ProfileTemplate(
        display_name="Property Boundary",
        description="Detect after-hours motion within your property perimeter.",
        drawing_tool="rectangle_polygon",
        zone_types=["property"],
        min_zones=1,
        max_zones=2,
        default_config={"severity": "high", "active_hours": "outside_business"},
        drawing_instructions="Outline the property boundary you want to monitor after hours.",
    ),
    "anti_theft": ProfileTemplate(
        display_name="Anti-Theft",
        description="Alert when someone exits without passing through checkout.",
        drawing_tool="rectangle_polygon",
        zone_types=["checkout", "exit_zone"],
        min_zones=2,
        max_zones=4,
        default_config={"severity": "high"},
        drawing_instructions="First, outline the checkout/POS area. Then outline each exit door.",
    ),
    "weapons_scan": ProfileTemplate(
        display_name="Weapons Scan",
        description="Critical alert on weapon detection. Notifies owner and Horizon support.",
        drawing_tool="rectangle_polygon",
        zone_types=["weapons_scan"],
        min_zones=1,
        max_zones=3,
        default_config={
            "severity": "critical",
            "extra_recipients": [{"channel": "email", "address": "support@horizonsvc.com"}],
            "immediate_dispatch": True,
        },
        drawing_instructions="Draw a rectangle over the area to scan for weapons.",
    ),
}
