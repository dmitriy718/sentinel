"""PyTorch GPU/tensor GCC-PHAT Direction of Arrival (DOA) & acoustic stage (F4.12)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import math
import time
from typing import Any

try:
    import numpy as np
except ImportError:  # pragma: no cover - slim sentinel-core container omits numpy
    np = None  # type: ignore[assignment]

try:
    import torch
except ImportError:  # pragma: no cover - slim sentinel-core container omits torch
    torch = None  # type: ignore[assignment]

from sentinel.services.quiet_coalescer import QuietCoalescer

SPEED_OF_SOUND_MPS = 343.0


@dataclass(frozen=True)
class AcousticDOAResult:
    camera_id: int
    azimuth_deg: float
    tau_s: float
    coherence: float
    rms_db: float
    emit_alert: bool


def _radix2_fft(seq: list[complex], invert: bool = False) -> list[complex]:
    """Iterative in-place radix-2 Cooley-Tukey FFT for stdlib-only core API fallback."""
    n = len(seq)
    j = 0
    for i in range(1, n):
        bit = n >> 1
        while j & bit:
            j ^= bit
            bit >>= 1
        j ^= bit
        if i < j:
            seq[i], seq[j] = seq[j], seq[i]

    length = 2
    while length <= n:
        angle = 2.0 * math.pi / length * (1.0 if invert else -1.0)
        wlen = complex(math.cos(angle), math.sin(angle))
        half = length // 2
        for i in range(0, n, length):
            w = 1.0 + 0.0j
            for k in range(half):
                u = seq[i + k]
                v = seq[i + k + half] * w
                seq[i + k] = u + v
                seq[i + k + half] = u - v
                w *= wlen
        length <<= 1

    if invert:
        inv_n = 1.0 / float(n)
        for i in range(n):
            seq[i] *= inv_n
    return seq


def _gcc_phat_stdlib(
    ch0: Any,
    ch1: Any,
    *,
    sample_rate: int,
    mic_spacing_m: float,
) -> tuple[float, float, float]:
    s0 = [float(x) for x in ch0]
    s1 = [float(x) for x in ch1]
    n = min(len(s0), len(s1))
    if n < 8:
        return 0.0, 0.0, 0.0
    m0 = sum(s0[:n]) / float(n)
    m1 = sum(s1[:n]) / float(n)
    n_fft = 1 << (2 * n - 1).bit_length()
    a0 = [complex(x - m0, 0.0) for x in s0[:n]] + [0.0j] * (n_fft - n)
    a1 = [complex(x - m1, 0.0) for x in s1[:n]] + [0.0j] * (n_fft - n)

    f0 = _radix2_fft(a0, invert=False)
    f1 = _radix2_fft(a1, invert=False)
    r_phat = []
    for x1_k, x0_k in zip(f1, f0):
        prod = x1_k * x0_k.conjugate()
        mag = max(1e-8, abs(prod))
        r_phat.append(prod / mag)
    cc = [c.real for c in _radix2_fft(r_phat, invert=True)]

    max_tau = max(1e-5, float(mic_spacing_m) / SPEED_OF_SOUND_MPS)
    max_shift = max(1, min(n_fft // 2, int(math.ceil(max_tau * float(sample_rate)))))
    cc_win = cc[n_fft - max_shift :] + cc[: max_shift + 1]
    peak_idx = max(range(len(cc_win)), key=cc_win.__getitem__)
    shift = peak_idx - max_shift
    peak_val = cc_win[peak_idx]
    coherence = max(0.0, min(1.0, peak_val * float(n_fft) / max(1.0, float(n))))
    tau_s = float(shift) / float(sample_rate)
    sin_theta = max(-1.0, min(1.0, (tau_s * SPEED_OF_SOUND_MPS) / max(1e-4, float(mic_spacing_m))))
    return round(math.degrees(math.asin(sin_theta)), 2), tau_s, round(coherence, 4)


def gcc_phat_doa_deg(
    ch0: Any,
    ch1: Any,
    *,
    sample_rate: int = 16000,
    mic_spacing_m: float = 0.12,
    device: str | None = None,
) -> tuple[float, float, float]:
    """Compute GCC-PHAT TDOA azimuth (degrees) between ``ch0`` and ``ch1`` on GPU/torch."""
    if torch is None:
        return _gcc_phat_stdlib(
            ch0, ch1, sample_rate=sample_rate, mic_spacing_m=mic_spacing_m
        )
    target_dev = (
        torch.device(device)
        if device is not None
        else torch.device("cuda:0" if torch.cuda.is_available() else "cpu")
    )
    t0 = torch.as_tensor(ch0, dtype=torch.float32, device=target_dev).reshape(-1)
    t1 = torch.as_tensor(ch1, dtype=torch.float32, device=target_dev).reshape(-1)
    n = min(int(t0.numel()), int(t1.numel()))
    if n < 8:
        return 0.0, 0.0, 0.0
    t0 = t0[:n] - t0[:n].mean()
    t1 = t1[:n] - t1[:n].mean()

    n_fft = 1 << (2 * n - 1).bit_length()
    x0 = torch.fft.rfft(t0, n=n_fft)
    x1 = torch.fft.rfft(t1, n=n_fft)
    # Cross-spectrum x1 * conj(x0): positive shift k implies ch1 arrives k samples after ch0
    r_mat = x1 * torch.conj(x0)
    r_phat = r_mat / torch.clamp(torch.abs(r_mat), min=1e-8)
    cc = torch.fft.irfft(r_phat, n=n_fft)

    max_tau = max(1e-5, float(mic_spacing_m) / SPEED_OF_SOUND_MPS)
    max_shift = max(1, min(n_fft // 2, int(math.ceil(max_tau * float(sample_rate)))))
    pos = cc[: max_shift + 1]
    neg = cc[n_fft - max_shift :]
    cc_win = torch.cat([neg, pos], dim=0)

    peak_idx = int(torch.argmax(cc_win).item())
    shift = peak_idx - max_shift
    peak_val = float(cc_win[peak_idx].item())
    coherence = max(0.0, min(1.0, peak_val * float(n_fft) / max(1.0, float(n))))

    tau_s = float(shift) / float(sample_rate)
    sin_theta = max(-1.0, min(1.0, (tau_s * SPEED_OF_SOUND_MPS) / max(1e-4, float(mic_spacing_m))))
    azimuth_deg = math.degrees(math.asin(sin_theta))
    return round(azimuth_deg, 2), tau_s, round(coherence, 4)


class AcousticArrayStage:
    """Multi-channel DOA + RMS impulse monitor gated calmly via ``QuietCoalescer``."""

    def __init__(
        self,
        *,
        mic_spacing_m: float = 0.12,
        rms_trigger_db: float = 78.0,
        hold_s: float = 0.0,
        cooldown_s: float = 60.0,
        device: str | None = None,
        coalescer: QuietCoalescer | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.mic_spacing_m = float(mic_spacing_m)
        self.rms_trigger_db = float(rms_trigger_db)
        self.device = device
        self._clock = clock
        self._coalescer = coalescer or QuietCoalescer(
            hold_s=hold_s, cooldown_s=cooldown_s, clock=clock
        )

    def analyze_multichannel(
        self,
        camera_id: int,
        stereo_pcm: Any,
        *,
        sample_rate: int = 16000,
        ts: float | None = None,
    ) -> AcousticDOAResult:
        if np is not None:
            arr = np.asarray(stereo_pcm)
            if arr.ndim != 2 or arr.shape[0] < 2:
                raise ValueError(f"Expected stereo PCM shaped (2, N), got {tuple(arr.shape)}")
            if np.issubdtype(arr.dtype, np.integer):
                norm = arr.astype(np.float32) / float(np.iinfo(arr.dtype).max)
            else:
                norm = arr.astype(np.float32)
            rms = float(np.sqrt(np.mean(norm ** 2)))
            ch0_in: Any = norm[0]
            ch1_in: Any = norm[1]
        else:
            if not isinstance(stereo_pcm, (list, tuple)) or len(stereo_pcm) < 2:
                raise ValueError("Expected stereo PCM with 2 channels")
            ch0_in = [float(x) for x in stereo_pcm[0]]
            ch1_in = [float(x) for x in stereo_pcm[1]]
            total_n = len(ch0_in) + len(ch1_in)
            if total_n == 0:
                raise ValueError("Expected non-empty stereo PCM")
            sq_sum = sum(v * v for v in ch0_in) + sum(v * v for v in ch1_in)
            rms = math.sqrt(sq_sum / float(total_n))

        rms_db = max(0.0, 20.0 * math.log10(rms + 1e-7) + 94.0)
        az_deg, tau_s, coh = gcc_phat_doa_deg(
            ch0_in,
            ch1_in,
            sample_rate=sample_rate,
            mic_spacing_m=self.mic_spacing_m,
            device=self.device,
        )
        active = rms_db >= self.rms_trigger_db
        decision = self._coalescer.evaluate(
            int(camera_id),
            "acoustic_doa",
            active=active,
            ts=ts,
            confidence=min(1.0, max(0.5, coh + 0.3)) if active else 0.0,
        )
        return AcousticDOAResult(
            camera_id=int(camera_id),
            azimuth_deg=az_deg,
            tau_s=tau_s,
            coherence=coh,
            rms_db=round(rms_db, 2),
            emit_alert=decision.emit,
        )
