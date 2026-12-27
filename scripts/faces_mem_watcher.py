#!/usr/bin/env python3
"""Host-side memory watcher & automatic cgroup limit escalator for Sentinel's faces service.

Monitors the running ``faces`` container memory percentage and OOM/restart state.
If more than ``max_alerts_before_raise`` (default: 2 -> triggers on the 3rd alert)
distinct memory-pressure alerts occur within a rolling ``window_minutes`` window,
it raises the container's live memory limit via ``docker update`` (no restart) and
records the new ``mem_limit`` into the compose override file if configured.
"""

from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any, Callable
import uuid


def _utc_iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else time.time(), tz=timezone.utc).isoformat()


def _parse_mem_pct(mem_pct_raw: str) -> float:
    cleaned = str(mem_pct_raw).strip().rstrip("%")
    try:
        return float(cleaned)
    except ValueError:
        return 0.0


@dataclass
class WatcherDecision:
    action: str  # "ok" | "alert" | "escalate"
    reason: str
    alerts_in_window: int
    old_limit_mb: int
    new_limit_mb: int


@dataclass
class FacesMemWatcher:
    """Rolling-window memory pressure evaluator for the ``faces`` container."""

    threshold_pct: float = 92.0
    window_s: float = 900.0  # 15 minutes
    max_alerts_before_raise: int = 2  # > 2 means 3rd alert triggers escalation
    min_alert_gap_s: float = 60.0
    step_mb: int = 512
    max_limit_mb: int = 3072
    initial_limit_mb: int = 1024
    clock: Callable[[], float] = time.time

    current_limit_mb: int = field(init=False)
    alert_timestamps: deque[float] = field(default_factory=deque, init=False)
    last_alert_ts: float = field(default=-1e12, init=False)
    last_escalation_ts: float = field(default=-1e12, init=False)
    total_alerts: int = field(default=0, init=False)
    escalations: list[dict[str, Any]] = field(default_factory=list, init=False)

    def __post_init__(self) -> None:
        self.current_limit_mb = int(self.initial_limit_mb)

    def evaluate(
        self,
        *,
        mem_pct: float,
        current_limit_mb: int | None = None,
        oom_killed: bool = False,
        now: float | None = None,
    ) -> WatcherDecision:
        ts = float(now if now is not None else self.clock())
        if current_limit_mb is not None and current_limit_mb > 0:
            self.current_limit_mb = int(current_limit_mb)

        # Prune alerts outside the rolling window
        while self.alert_timestamps and (ts - self.alert_timestamps[0]) > self.window_s:
            self.alert_timestamps.popleft()

        pressure = oom_killed or (float(mem_pct) >= self.threshold_pct)
        if not pressure:
            return WatcherDecision(
                action="ok",
                reason=f"mem_pct={mem_pct:.1f}% < {self.threshold_pct:.1f}%",
                alerts_in_window=len(self.alert_timestamps),
                old_limit_mb=self.current_limit_mb,
                new_limit_mb=self.current_limit_mb,
            )

        # Debounce burst samples from a single spike when not OOMKilled
        if not oom_killed and (ts - self.last_alert_ts) < self.min_alert_gap_s:
            return WatcherDecision(
                action="ok",
                reason=f"debounced within {self.min_alert_gap_s:.0f}s alert gap",
                alerts_in_window=len(self.alert_timestamps),
                old_limit_mb=self.current_limit_mb,
                new_limit_mb=self.current_limit_mb,
            )

        self.last_alert_ts = ts
        self.total_alerts += 1
        self.alert_timestamps.append(ts)
        count = len(self.alert_timestamps)

        if count > self.max_alerts_before_raise and self.current_limit_mb < self.max_limit_mb:
            old_mb = self.current_limit_mb
            new_mb = min(self.max_limit_mb, old_mb + self.step_mb)
            self.current_limit_mb = new_mb
            self.last_escalation_ts = ts
            self.alert_timestamps.clear()
            reason = (
                f"OOMKilled or mem_pct={mem_pct:.1f}% alerted {count} times "
                f"(> {self.max_alerts_before_raise}) within {self.window_s / 60:.0f}m; "
                f"raising limit {old_mb}m -> {new_mb}m"
            )
            self.escalations.append(
                {
                    "ts": _utc_iso(ts),
                    "old_limit_mb": old_mb,
                    "new_limit_mb": new_mb,
                    "trigger_mem_pct": round(mem_pct, 2),
                    "oom_killed": oom_killed,
                    "reason": reason,
                }
            )
            return WatcherDecision(
                action="escalate",
                reason=reason,
                alerts_in_window=0,
                old_limit_mb=old_mb,
                new_limit_mb=new_mb,
            )

        return WatcherDecision(
            action="alert",
            reason=(
                f"faces memory alert {count}/{self.max_alerts_before_raise + 1} "
                f"in {self.window_s / 60:.0f}m window (mem_pct={mem_pct:.1f}%, oom={oom_killed})"
            ),
            alerts_in_window=count,
            old_limit_mb=self.current_limit_mb,
            new_limit_mb=self.current_limit_mb,
        )

    def snapshot(self, *, latest_mem_pct: float | None = None, container: str = "") -> dict[str, Any]:
        return {
            "container": container,
            "updated_at": _utc_iso(self.clock()),
            "threshold_pct": self.threshold_pct,
            "window_minutes": round(self.window_s / 60.0, 2),
            "max_alerts_before_raise": self.max_alerts_before_raise,
            "step_mb": self.step_mb,
            "max_limit_mb": self.max_limit_mb,
            "current_limit_mb": self.current_limit_mb,
            "latest_mem_pct": latest_mem_pct,
            "alerts_in_window": len(self.alert_timestamps),
            "total_alerts": self.total_alerts,
            "escalations": list(self.escalations),
        }


def inspect_container_memory(container: str) -> tuple[float, int, bool] | None:
    """Return ``(mem_pct, limit_mb, oom_killed)`` for ``container`` via Docker CLI."""
    docker = shutil.which("docker")
    if not docker:
        return None
    try:
        st_raw = subprocess.check_output(
            [docker, "stats", "--no-stream", "--format", "{{.MemPerc}}", "--", container],
            stderr=subprocess.DEVNULL,
            timeout=6.0,
            text=True,
        ).strip()
        insp_raw = subprocess.check_output(
            [docker, "inspect", "--format", "{{.HostConfig.Memory}}|{{.State.OOMKilled}}", "--", container],
            stderr=subprocess.DEVNULL,
            timeout=6.0,
            text=True,
        ).strip()
    except Exception:
        return None
    parts = insp_raw.split("|")
    mem_bytes = int(parts[0]) if parts and parts[0].isdigit() else 0
    oom = len(parts) > 1 and parts[1].strip().lower() == "true"
    limit_mb = int(round(mem_bytes / (1024 * 1024))) if mem_bytes > 0 else 1024
    return _parse_mem_pct(st_raw), limit_mb, oom


def persist_compose_override_limit(compose_path: Path, service_name: str, new_limit_mb: int) -> bool:
    """Ensure ``services.<service_name>.mem_limit: <new_limit_mb>m`` is set in ``compose_path``."""
    if not compose_path.exists():
        return False
    text = compose_path.read_text(encoding="utf-8")
    pattern = re.compile(
        rf"(^\s*{re.escape(service_name)}:\s*\n(?:[ \t]+.*\n)*?)([ \t]+mem_limit:\s*\S+)",
        flags=re.MULTILINE,
    )
    if pattern.search(text):
        updated = pattern.sub(rf"\1    mem_limit: {new_limit_mb}m", text, count=1)
    else:
        svc_pattern = re.compile(rf"(^\s*{re.escape(service_name)}:\s*\n)", flags=re.MULTILINE)
        if svc_pattern.search(text):
            updated = svc_pattern.sub(rf"\1    mem_limit: {new_limit_mb}m\n", text, count=1)
        else:
            return False
    tmp = compose_path.with_name(f".{compose_path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(updated, encoding="utf-8")
        tmp.replace(compose_path)
    finally:
        tmp.unlink(missing_ok=True)
    return True


def apply_container_memory_limit(
    container: str,
    new_limit_mb: int,
    *,
    compose_override: Path | None = None,
    service_name: str = "faces",
) -> None:
    """Raise a running Docker container's memory & swap limit live without restarting it."""
    docker = shutil.which("docker")
    if not docker:
        raise RuntimeError("docker CLI not found")
    swap_mb = new_limit_mb * 2
    subprocess.run(
        [docker, "update", "--memory", f"{new_limit_mb}m", "--memory-swap", f"{swap_mb}m", "--", container],
        check=True,
        timeout=15.0,
    )
    if compose_override is not None:
        persist_compose_override_limit(compose_override, service_name, new_limit_mb)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Sentinel faces memory watcher & auto-escalator")
    parser.add_argument("--container", default=os.getenv("FACES_CONTAINER", "sentinel-e2e-faces-1"))
    parser.add_argument("--threshold-pct", type=float, default=92.0)
    parser.add_argument("--window-minutes", type=float, default=15.0)
    parser.add_argument("--max-alerts-before-raise", type=int, default=2)
    parser.add_argument("--min-alert-gap-seconds", type=float, default=60.0)
    parser.add_argument("--step-mb", type=int, default=512)
    parser.add_argument("--max-limit-mb", type=int, default=3072)
    parser.add_argument("--poll-seconds", type=float, default=30.0)
    parser.add_argument("--compose-override", default=os.getenv("COMPOSE_OVERRIDE", ""))
    parser.add_argument("--state-file", default=os.getenv("WATCHER_STATE_FILE", "stress-72h/faces_watcher.json"))
    parser.add_argument("--once", action="store_true", help="Evaluate a single sample and exit")
    args = parser.parse_args()

    state_path = Path(args.state_file).expanduser().resolve()
    compose_path = Path(args.compose_override).expanduser().resolve() if args.compose_override else None
    watcher = FacesMemWatcher(
        threshold_pct=args.threshold_pct,
        window_s=args.window_minutes * 60.0,
        max_alerts_before_raise=args.max_alerts_before_raise,
        min_alert_gap_s=args.min_alert_gap_seconds,
        step_mb=args.step_mb,
        max_limit_mb=args.max_limit_mb,
    )

    while True:
        sample = inspect_container_memory(args.container)
        latest_pct: float | None = None
        if sample is not None:
            mem_pct, limit_mb, oom = sample
            latest_pct = mem_pct
            decision = watcher.evaluate(mem_pct=mem_pct, current_limit_mb=limit_mb, oom_killed=oom)
            if decision.action == "escalate":
                try:
                    apply_container_memory_limit(
                        args.container,
                        decision.new_limit_mb,
                        compose_override=compose_path,
                    )
                    print(f"[{_utc_iso()}] ESCALATED {args.container}: {decision.reason}", flush=True)
                except Exception as exc:
                    print(f"[{_utc_iso()}] ESCALATION_ERROR: {exc}", flush=True)
            elif decision.action == "alert":
                print(f"[{_utc_iso()}] ALERT: {decision.reason}", flush=True)
        snap = watcher.snapshot(latest_mem_pct=latest_pct, container=args.container)
        _atomic_write_json(state_path, snap)
        if args.once:
            break
        time.sleep(max(5.0, args.poll_seconds))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
