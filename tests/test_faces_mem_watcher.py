"""Tests for Sentinel faces container memory watcher & automatic limit escalator."""

from __future__ import annotations

from scripts.faces_mem_watcher import FacesMemWatcher, persist_compose_override_limit


def test_raises_limit_only_after_more_than_two_alerts_within_window():
    t = [1000.0]
    w = FacesMemWatcher(
        threshold_pct=92.0,
        window_s=900.0,
        max_alerts_before_raise=2,
        min_alert_gap_s=60.0,
        step_mb=512,
        max_limit_mb=3072,
        initial_limit_mb=1024,
        clock=lambda: t[0],
    )

    # Normal reading stays ok
    d0 = w.evaluate(mem_pct=91.3, current_limit_mb=1024)
    assert d0.action == "ok"

    # Alert 1
    t[0] = 1100.0
    d1 = w.evaluate(mem_pct=94.0)
    assert d1.action == "alert"
    assert d1.alerts_in_window == 1
    assert d1.new_limit_mb == 1024

    # Debounced burst sample within 60s does not double-count
    t[0] = 1120.0
    assert w.evaluate(mem_pct=95.0).action == "ok"

    # Alert 2 (still <= 2 alerts, must not raise yet)
    t[0] = 1200.0
    d2 = w.evaluate(mem_pct=95.5)
    assert d2.action == "alert"
    assert d2.alerts_in_window == 2
    assert d2.new_limit_mb == 1024

    # Alert 3 (> 2 alerts within 15m window -> raise 1024 -> 1536 MB)
    t[0] = 1300.0
    d3 = w.evaluate(mem_pct=96.2)
    assert d3.action == "escalate"
    assert d3.old_limit_mb == 1024
    assert d3.new_limit_mb == 1536
    assert len(w.escalations) == 1
    assert w.alert_timestamps == w.alert_timestamps.__class__()  # window reset after escalation


def test_old_alerts_outside_window_expire_before_escalation():
    t = [0.0]
    w = FacesMemWatcher(window_s=600.0, max_alerts_before_raise=2, min_alert_gap_s=30.0, clock=lambda: t[0])

    t[0] = 100.0
    assert w.evaluate(mem_pct=95.0).action == "alert"
    t[0] = 200.0
    assert w.evaluate(mem_pct=95.0).action == "alert"

    # 12 minutes pass -> prior alerts expire
    t[0] = 950.0
    d = w.evaluate(mem_pct=95.0)
    assert d.action == "alert"
    assert d.alerts_in_window == 1
    assert d.new_limit_mb == 1024


def test_persist_compose_override_limit_updates_and_inserts(tmp_path):
    ov = tmp_path / "compose.gpu-e2e.yml"
    ov.write_text(
        "services:\n  inference:\n    image: sentinel-inference:4.0.0\n  faces:\n    image: sentinel-inference:4.0.0\n",
        encoding="utf-8",
    )
    assert persist_compose_override_limit(ov, "faces", 1536) is True
    assert "    mem_limit: 1536m\n" in ov.read_text(encoding="utf-8")

    # Subsequent escalation updates existing mem_limit cleanly
    assert persist_compose_override_limit(ov, "faces", 2048) is True
    txt = ov.read_text(encoding="utf-8")
    assert "mem_limit: 2048m" in txt
    assert "mem_limit: 1536m" not in txt
