"""Multi-Condition Visual Zone Logic & Boolean Rule Canvas Engine."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger("sentinel.rule_engine")


@dataclass
class SceneTrack:
    """Telemetry for a detected object in the scene."""

    track_id: int
    class_name: str
    bbox: list[float]  # [x1, y1, x2, y2]
    dwell_time_seconds: float = 0.0
    speed: float = 0.0
    current_zones: list[str] = field(default_factory=list)
    crossed_tripwires: list[str] = field(default_factory=list)

    @property
    def centroid(self) -> tuple[float, float]:
        if len(self.bbox) == 4:
            return ((self.bbox[0] + self.bbox[2]) / 2.0, (self.bbox[1] + self.bbox[3]) / 2.0)
        return (0.0, 0.0)


@dataclass
class SceneFrameState:
    """State of all active tracks and zones for a single camera frame."""

    camera_id: int
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    tracks: list[SceneTrack] = field(default_factory=list)


@dataclass
class RuleEvaluationResult:
    """Result of evaluating a visual rule graph."""

    triggered: bool
    rule_name: str
    activated_conditions: list[str]
    matching_track_ids: list[int]
    explanation: str
    evaluated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


class VisualRuleEvaluator:
    """
    Evaluates node-based visual Boolean rule graphs.
    Example Rule AST:
    {
      "type": "AND",
      "children": [
        {"type": "zone_presence", "zone": "Zone A", "class_name": "person"},
        {"type": "loiter", "zone": "Zone A", "class_name": "person", "min_seconds": 30.0},
        {"type": "zone_absence", "zone": "Zone B", "class_name": "vehicle"}
      ]
    }
    """

    def evaluate(
        self,
        graph_ast: dict[str, Any],
        frame_state: SceneFrameState,
        rule_name: str = "Custom Rule",
    ) -> RuleEvaluationResult:
        """Evaluate rule AST against the scene frame state."""
        activated: list[str] = []
        matching_tracks: set[int] = set()

        triggered, expl = self._eval_node(graph_ast, frame_state, activated, matching_tracks)

        return RuleEvaluationResult(
            triggered=triggered,
            rule_name=rule_name,
            activated_conditions=activated,
            matching_track_ids=sorted(list(matching_tracks)),
            explanation=expl,
        )

    def _eval_node(
        self,
        node: dict[str, Any],
        state: SceneFrameState,
        activated: list[str],
        matching_tracks: set[int],
    ) -> tuple[bool, str]:
        """Recursively evaluate AST node."""
        node_type = node.get("type", "").upper()

        # Logical Operators
        if node_type == "AND":
            children = node.get("children", [])
            if not children:
                return True, "Empty AND"
            sub_exps = []
            for ch in children:
                res, expl = self._eval_node(ch, state, activated, matching_tracks)
                sub_exps.append(expl)
                if not res:
                    return False, f"FAILED: ({' AND '.join(sub_exps)})"
            return True, f"({ ' AND '.join(sub_exps) })"

        elif node_type == "OR":
            children = node.get("children", [])
            if not children:
                return False, "Empty OR"
            sub_exps = []
            matched = False
            for ch in children:
                res, expl = self._eval_node(ch, state, activated, matching_tracks)
                sub_exps.append(expl)
                if res:
                    matched = True
            return matched, f"({' OR '.join(sub_exps)})"

        elif node_type == "NOT":
            child = node.get("child", {})
            res, expl = self._eval_node(child, state, activated, matching_tracks)
            return not res, f"NOT({expl})"

        elif node_type == "THRESHOLD" or node_type == "N_OF_M":
            children = node.get("children", [])
            k = int(node.get("min_count", 1))
            true_count = 0
            sub_exps = []
            for ch in children:
                res, expl = self._eval_node(ch, state, activated, matching_tracks)
                if res:
                    true_count += 1
                sub_exps.append(expl)
            passed = true_count >= k
            return passed, f"[{true_count}/{len(children)} >= {k}] ({', '.join(sub_exps)})"

        # Atomic Conditions
        cond_type = node.get("type", "").lower()
        zone = node.get("zone", "")
        req_class = node.get("class_name", "").lower()

        if cond_type == "zone_presence":
            matched_t = [
                t
                for t in state.tracks
                if (not req_class or t.class_name.lower() == req_class)
                and (not zone or zone in t.current_zones)
            ]
            if matched_t:
                for t in matched_t:
                    matching_tracks.add(t.track_id)
                cond_desc = f"{req_class or 'object'} present in {zone or 'any zone'}"
                activated.append(cond_desc)
                return True, cond_desc
            return False, f"no {req_class or 'object'} in {zone or 'any zone'}"

        elif cond_type == "zone_absence":
            present = [
                t
                for t in state.tracks
                if (not req_class or t.class_name.lower() == req_class)
                and (not zone or zone in t.current_zones)
            ]
            if not present:
                cond_desc = f"no {req_class or 'object'} in {zone or 'any zone'}"
                activated.append(cond_desc)
                return True, cond_desc
            return False, f"{req_class or 'object'} unexpectedly found in {zone or 'any zone'}"

        elif cond_type == "loiter":
            min_sec = float(node.get("min_seconds", 30.0))
            loitering = [
                t
                for t in state.tracks
                if (not req_class or t.class_name.lower() == req_class)
                and (not zone or zone in t.current_zones)
                and t.dwell_time_seconds >= min_sec
            ]
            if loitering:
                for t in loitering:
                    matching_tracks.add(t.track_id)
                max_dwell = max(t.dwell_time_seconds for t in loitering)
                cond_desc = f"{req_class or 'object'} loitering in {zone} for {max_dwell:.1f}s (>= {min_sec}s)"
                activated.append(cond_desc)
                return True, cond_desc
            return False, f"no {req_class or 'object'} loitering in {zone} >= {min_sec}s"

        elif cond_type == "occupancy_count":
            target_count = int(node.get("count", 1))
            operator = node.get("operator", ">=")
            in_zone = [
                t
                for t in state.tracks
                if (not req_class or t.class_name.lower() == req_class)
                and (not zone or zone in t.current_zones)
            ]
            actual = len(in_zone)

            passed = False
            if operator == ">=" and actual >= target_count:
                passed = True
            elif operator == ">" and actual > target_count:
                passed = True
            elif operator == "<=" and actual <= target_count:
                passed = True
            elif operator == "<" and actual < target_count:
                passed = True
            elif operator == "==" and actual == target_count:
                passed = True

            desc = f"occupancy of {req_class or 'objects'} in {zone} is {actual} ({operator} {target_count})"
            if passed:
                for t in in_zone:
                    matching_tracks.add(t.track_id)
                activated.append(desc)
                return True, desc
            return False, desc

        elif cond_type == "speed_threshold":
            min_speed = float(node.get("min_speed", 50.0))
            speeding = [
                t
                for t in state.tracks
                if (not req_class or t.class_name.lower() == req_class)
                and t.speed >= min_speed
            ]
            if speeding:
                for t in speeding:
                    matching_tracks.add(t.track_id)
                max_spd = max(t.speed for t in speeding)
                desc = f"{req_class or 'object'} speed {max_spd:.1f} >= {min_speed}"
                activated.append(desc)
                return True, desc
            return False, f"speed < {min_speed}"

        elif cond_type == "tripwire_crossing":
            tripwire_id = node.get("tripwire_id", "")
            crossed = [
                t
                for t in state.tracks
                if (not req_class or t.class_name.lower() == req_class)
                and (not tripwire_id or tripwire_id in t.crossed_tripwires)
            ]
            if crossed:
                for t in crossed:
                    matching_tracks.add(t.track_id)
                desc = f"{req_class or 'object'} crossed tripwire {tripwire_id}"
                activated.append(desc)
                return True, desc
            return False, f"no tripwire crossing for {tripwire_id}"

        # Unknown node
        return False, f"unknown node type '{node.get('type')}'"


# Global evaluator singleton
global_rule_evaluator = VisualRuleEvaluator()
