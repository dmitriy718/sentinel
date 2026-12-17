"""Sentinel 4.0 Task 5 tests (F4.03): Optical tamper forensics & quiet coalescer hysteresis."""

from __future__ import annotations

import torch

from sentinel.inference.tamper_cuda import TamperForensicsStage
from sentinel.services.quiet_coalescer import QuietCoalescer


def _textured_frame(h: int = 128, w: int = 128, shift: int = 0) -> torch.Tensor:
    y = torch.arange(h, dtype=torch.float32).unsqueeze(1)
    x = (torch.arange(w, dtype=torch.float32) + shift).unsqueeze(0)
    pat = ((torch.sin(x * 0.45) * torch.cos(y * 0.45) + 1.0) * 110.0).clamp(0, 255).to(torch.uint8)
    return pat.unsqueeze(0).repeat(3, 1, 1).contiguous()


def test_quiet_coalescer_suppresses_glitches_and_repeats():
    clock = [100.0]
    qc = QuietCoalescer(hold_s=2.0, clear_hysteresis_s=1.0, cooldown_s=30.0, clock=lambda: clock[0])

    # Transient glitch < 2.0s must NOT emit
    d1 = qc.evaluate(1, "tamper_occlusion", active=True)
    assert d1.emit is False and d1.transition == "pending"
    clock[0] = 100.8
    d_clear = qc.evaluate(1, "tamper_occlusion", active=False)
    assert d_clear.emit is False

    # Sustained >= 2.0s enters cleanly ONCE and suppresses duplicates during cooldown
    clock[0] = 105.0
    assert qc.evaluate(1, "tamper_occlusion", active=True).emit is False
    clock[0] = 107.2
    entered = qc.evaluate(1, "tamper_occlusion", active=True)
    assert entered.emit is True and entered.transition == "entered"

    clock[0] = 108.0
    dup = qc.evaluate(1, "tamper_occlusion", active=True)
    assert dup.emit is False and dup.transition == "suppressed" and dup.suppressed_count == 1


def test_tamper_forensics_detects_spray_blackout_redirect_with_calm_hysteresis():
    clock = [0.0]
    stage = TamperForensicsStage(hold_s=2.0, clock=lambda: clock[0])

    # Establish baseline texture
    base = _textured_frame()
    r0 = stage.analyze(1, base)
    assert r0.tamper_type == "none" and r0.confirmed is False

    # Brief 0.5s lens occlusion (moth / passerby) must stay unconfirmed (quiet!)
    black = torch.zeros((3, 128, 128), dtype=torch.uint8)
    clock[0] = 0.5
    transient = stage.analyze(1, black)
    assert transient.tamper_type == "blackout"
    assert transient.confirmed is False

    # Recover immediately -> resets pending state cleanly
    clock[0] = 1.0
    rec = stage.analyze(1, base)
    assert rec.tamper_type == "none" and rec.confirmed is False

    # Sustained occlusion >= 2.0s confirms cleanly
    clock[0] = 10.0
    stage.analyze(1, black)
    clock[0] = 12.2
    confirmed_blackout = stage.analyze(1, black)
    assert confirmed_blackout.tamper_type == "blackout"
    assert confirmed_blackout.confirmed is True
    assert confirmed_blackout.emit_alert is True

    # Next steady polluted frame stays quiet (coalesced)
    clock[0] = 13.0
    steady = stage.analyze(1, black)
    assert steady.confirmed is True
    assert steady.emit_alert is False

    # Camera 2 redirect (large shift)
    stage2 = TamperForensicsStage(hold_s=2.0, clock=lambda: clock[0])
    stage2.analyze(2, _textured_frame(shift=0))
    clock[0] = 20.0
    moved = _textured_frame(shift=24)
    # Force strong structural mismatch via inverted half
    moved[:, :64, :] = 10
    stage2.analyze(2, moved)
    clock[0] = 22.5
    r_redir = stage2.analyze(2, moved)
    assert r_redir.tamper_type in {"redirect", "occlusion", "spray_blur"}
    assert r_redir.confirmed is True


def test_tamper_forensics_cuda_tensor_bus_if_cuda():
    if not torch.cuda.is_available():
        return
    stage = TamperForensicsStage(hold_s=0.0)
    tex = _textured_frame().cuda()
    r = stage.analyze(5, tex)
    assert r.tamper_type == "none"
    blur = torch.full((3, 128, 128), 140, dtype=torch.uint8, device="cuda")
    rb = stage.analyze(5, blur)
    assert rb.confirmed is True and rb.tamper_type in {"occlusion", "spray_blur", "blackout"}
