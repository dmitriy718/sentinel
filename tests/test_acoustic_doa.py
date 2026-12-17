"""Sentinel 4.0 Task 14 tests (F4.12): PyTorch GPU GCC-PHAT DOA & multichannel endpoint."""

from __future__ import annotations

import base64
import math

import numpy as np
import pytest
import torch

from sentinel.sensors.acoustic_doa import AcousticArrayStage, _gcc_phat_stdlib, gcc_phat_doa_deg


def test_gcc_phat_recovers_exact_synthetic_delay_azimuth():
    fs = 48000
    d_m = 0.14  # max lag ~ 19.6 samples -> clean angular resolution at 48kHz
    rng = np.random.default_rng(11)
    # Broadband white-noise burst so GCC-PHAT produces a razor-sharp delta peak
    base = np.zeros(4096, dtype=np.float32)
    base[500:2500] = rng.normal(0.0, 0.5, size=2000).astype(np.float32)

    delay_samples = 10  # tau = 10 / 48000 -> sin(theta) = (10/48000)*343/0.14 ≈ 0.5104 -> ~30.7 deg
    expected_deg = math.degrees(math.asin(max(-1.0, min(1.0, (delay_samples / fs) * 343.0 / d_m))))

    ch0 = base
    ch1 = np.roll(base, delay_samples)
    az_deg, tau_s, coh = gcc_phat_doa_deg(ch0, ch1, sample_rate=fs, mic_spacing_m=d_m, device="cpu")
    assert abs(az_deg - expected_deg) <= 3.5
    assert coh >= 0.4


def test_acoustic_array_stage_hysteresis_and_cuda_if_available():
    clock = [0.0]
    stage = AcousticArrayStage(hold_s=0.0, cooldown_s=30.0, clock=lambda: clock[0])
    fs = 16000
    t = np.arange(1024, dtype=np.float32) / fs
    loud = 0.8 * np.sin(2 * np.pi * 1500 * t)
    stereo = np.stack([loud, loud], axis=0)

    r1 = stage.analyze_multichannel(camera_id=1, stereo_pcm=stereo, sample_rate=fs)
    assert r1.emit_alert is True
    assert abs(r1.azimuth_deg) <= 2.0

    # Immediate repeat suppressed cleanly (quiet!)
    clock[0] = 1.0
    r2 = stage.analyze_multichannel(camera_id=1, stereo_pcm=stereo, sample_rate=fs)
    assert r2.emit_alert is False

    if torch.cuda.is_available():
        az_gpu, _, _ = gcc_phat_doa_deg(loud, loud, sample_rate=fs, mic_spacing_m=0.1, device="cuda:0")
        assert abs(az_gpu) <= 2.0


@pytest.mark.asyncio
async def test_acoustic_doa_endpoint_roundtrip(authed_client):
    stereo = np.zeros((2, 1024), dtype=np.int16)
    stereo[0, 100:600] = 12000
    stereo[1, 104:604] = 12000
    b64 = base64.b64encode(stereo.tobytes()).decode("ascii")
    res = await authed_client.post(
        "/api/acoustic/doa",
        json={"camera_id": 1, "stereo_pcm_base64": b64, "sample_rate": 16000, "mic_spacing_m": 0.14},
    )
    assert res.status_code == 200
    body = res.json()
    assert -90.0 <= body["azimuth_deg"] <= 90.0
    assert body["coherence"] >= 0.3


def test_gcc_phat_stdlib_fallback_matches_torch_path():
    fs = 48000
    d_m = 0.14
    rng = np.random.default_rng(7)
    base = np.zeros(1024, dtype=np.float32)
    base[100:600] = rng.normal(0.0, 0.4, size=500).astype(np.float32)
    ch1 = np.roll(base, 8)
    az_torch, _, _ = gcc_phat_doa_deg(base, ch1, sample_rate=fs, mic_spacing_m=d_m, device="cpu")
    az_std, _, coh_std = _gcc_phat_stdlib(base.tolist(), ch1.tolist(), sample_rate=fs, mic_spacing_m=d_m)
    assert abs(az_std - az_torch) <= 0.5
    assert coh_std >= 0.4
