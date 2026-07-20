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
        description="Detect people or vehicles within your property perimeter.",
        drawing_tool="rectangle_polygon",
        zone_types=["property"],
        min_zones=1,
        max_zones=2,
        default_config={"severity": "high"},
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
        description="Critical alert on weapon detection with a compatible model.",
        drawing_tool="rectangle_polygon",
        zone_types=["weapons_scan"],
        min_zones=1,
        max_zones=3,
        default_config={
            "severity": "critical",
            "immediate_dispatch": True,
        },
        drawing_instructions="Draw a rectangle over the area to scan for weapons.",
    ),
    "queue_monitor": ProfileTemplate(
        display_name="Queue Monitor",
        description="Alert when checkout lines get too long. Track wait times.",
        drawing_tool="rectangle_polygon",
        zone_types=["queue_zone"],
        min_zones=1,
        max_zones=6,
        default_config={
            "severity": "medium",
            "max_people": 3,
            "max_wait_seconds": 120,
        },
        drawing_instructions="Draw a rectangle over each checkout line or waiting area.",
    ),
    "smoke_fire": ProfileTemplate(
        display_name="Smoke & Fire",
        description="Detect smoke or flames via camera. Triggers critical safety alerts.",
        drawing_tool="rectangle_polygon",
        zone_types=["smoke_fire_zone"],
        min_zones=1,
        max_zones=4,
        default_config={
            "severity": "critical",
            "immediate_dispatch": True,
        },
        drawing_instructions="Draw a rectangle over the area to monitor for smoke or fire.",
    ),
    "license_plate": ProfileTemplate(
        display_name="License Plate Reader",
        description="Read and log license plates from parking lot cameras.",
        drawing_tool="rectangle_polygon",
        zone_types=["alpr_zone"],
        min_zones=1,
        max_zones=4,
        default_config={"severity": "info", "log_all_plates": True},
        drawing_instructions="Draw a rectangle over the lane or area where plates are visible.",
    ),
    "face_recognition": ProfileTemplate(
        display_name="Face Recognition",
        description="Identify known faces and alert on banned individuals or VIPs.",
        drawing_tool="rectangle_polygon",
        zone_types=["face_zone"],
        min_zones=1,
        max_zones=4,
        default_config={
            "severity": "medium",
            "alert_on_banned": True,
            "alert_on_unknown": False,
            "log_all_detections": True,
        },
        drawing_instructions="Draw a rectangle over the area where faces should be scanned (e.g., entrance, counter).",
    ),
}

# Presentation metadata belongs beside the authoritative template contract so
# dashboard clients never need a second, drifting copy of setup behavior.
PROFILE_PRESENTATION: dict[str, dict[str, str]] = {
    "foot_traffic": {"icon": "👣", "color": "#22c55e"},
    "restricted_area": {"icon": "🚫", "color": "#ef4444"},
    "merchandise_watch": {"icon": "🛍️", "color": "#f59e0b"},
    "parking": {"icon": "🅿️", "color": "#3b82f6"},
    "property_boundary": {"icon": "🏠", "color": "#06b6d4"},
    "anti_theft": {"icon": "🛡️", "color": "#8b5cf6"},
    "weapons_scan": {"icon": "⚠️", "color": "#dc2626"},
    "queue_monitor": {"icon": "👥", "color": "#14b8a6"},
    "smoke_fire": {"icon": "🔥", "color": "#f97316"},
    "license_plate": {"icon": "🚗", "color": "#6366f1"},
    "face_recognition": {"icon": "🙂", "color": "#a855f7"},
}
