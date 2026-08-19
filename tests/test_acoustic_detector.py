"""Unit tests for Acoustic Anomaly Detection Service."""

import numpy as np

from sentinel.services.acoustic_detector import (
    AcousticDetectorService,
    AcousticFeatureExtractor,
)


def _generate_sine_wave(freq_hz: float, duration_sec: float, sample_rate: int = 16000, amplitude: float = 0.8) -> np.ndarray:
    t = np.linspace(0, duration_sec, int(sample_rate * duration_sec), endpoint=False)
    wave = amplitude * np.sin(2 * np.pi * freq_hz * t)
    return (wave * 32767).astype(np.int16)


def _generate_gunshot_impulse(sample_rate: int = 16000) -> np.ndarray:
    # Rapid low-frequency blast transient with exponential decay
    t = np.linspace(0, 0.05, int(sample_rate * 0.05), endpoint=False)
    decay = np.exp(-t * 80.0)
    wave = np.sin(2 * np.pi * 220 * t) * decay
    return (wave * 32000).astype(np.int16)


def test_acoustic_feature_extraction():
    samples = _generate_sine_wave(freq_hz=1000.0, duration_sec=0.5, sample_rate=16000)
    features = AcousticFeatureExtractor.extract_features(samples, sample_rate=16000)

    assert features["rms_db"] > 60.0
    assert 900.0 <= features["peak_freq"] <= 1100.0
    assert features["mid_ratio"] > 0.40


def test_acoustic_classifier_threats():
    # 1. Test Gunshot impulse
    gunshot_pcm = _generate_gunshot_impulse()
    gunshot_dets = AcousticDetectorService.analyze_pcm_buffer(
        gunshot_pcm.tobytes(),
        sample_rate=16000,
        min_confidence=0.70,
    )
    assert any(d["anomaly_type"] == "gunshot" for d in gunshot_dets)

    # 2. Test Glass break (6000 Hz high frequency)
    glass_pcm = _generate_sine_wave(freq_hz=6000.0, duration_sec=0.2, sample_rate=16000, amplitude=0.9)
    glass_dets = AcousticDetectorService.analyze_pcm_buffer(
        glass_pcm.tobytes(),
        sample_rate=16000,
        min_confidence=0.70,
    )
    assert any(d["anomaly_type"] == "glass_break" for d in glass_dets)

    # 3. Test Alarm siren (1200 Hz tonal)
    alarm_pcm = _generate_sine_wave(freq_hz=1200.0, duration_sec=0.8, sample_rate=16000, amplitude=0.7)
    alarm_dets = AcousticDetectorService.analyze_pcm_buffer(
        alarm_pcm.tobytes(),
        sample_rate=16000,
        min_confidence=0.70,
    )
    assert any(d["anomaly_type"] == "alarm" for d in alarm_dets)
