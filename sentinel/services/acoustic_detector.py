"""Multi-Modal Acoustic Anomaly Detection Service."""

from __future__ import annotations

import logging
import math
from typing import Any

try:
    import numpy as np
except ImportError:
    np = None

logger = logging.getLogger("sentinel.services.acoustic_detector")


class AcousticFeatureExtractor:
    """Extracts temporal and spectral acoustic features from raw PCM audio buffers."""

    @staticmethod
    def extract_features(
        samples: Any,
        sample_rate: int = 16000,
    ) -> dict[str, float]:
        """
        Extract RMS dB level, spectral centroid, and frequency band energy distributions.
        """
        if np is None or samples is None or (hasattr(samples, "size") and samples.size == 0):
            return {
                "rms_db": 0.0,
                "peak_freq": 0.0,
                "spectral_centroid": 0.0,
                "low_ratio": 0.0,
                "mid_ratio": 0.0,
                "high_ratio": 0.0,
                "rise_time_ms": 0.0,
            }

        # Normalize to [-1.0, 1.0] if integer PCM
        if np.issubdtype(samples.dtype, np.integer):
            max_val = float(np.iinfo(samples.dtype).max)
            norm_samples = samples.astype(np.float32) / max_val
        else:
            norm_samples = samples.astype(np.float32)

        # 1. RMS and Peak Decibel estimation
        rms = float(np.sqrt(np.mean(norm_samples**2)))
        rms_db = max(0.0, 20.0 * math.log10(rms + 1e-7) + 94.0)
        peak_amp = float(np.max(np.abs(norm_samples)))
        peak_db = max(0.0, 20.0 * math.log10(peak_amp + 1e-7) + 94.0)

        # 2. FFT Spectral analysis
        n_fft = min(len(norm_samples), 2048)
        fft_vals = np.abs(np.fft.rfft(norm_samples[:n_fft]))
        freqs = np.fft.rfftfreq(n_fft, 1.0 / sample_rate)

        total_energy = float(np.sum(fft_vals) + 1e-7)
        peak_idx = int(np.argmax(fft_vals))
        peak_freq = float(freqs[peak_idx])

        # Spectral Centroid
        centroid = float(np.sum(freqs * fft_vals) / total_energy)

        # Frequency Band Ratios
        low_band = (freqs >= 20) & (freqs < 1000)
        mid_band = (freqs >= 1000) & (freqs < 4000)
        high_band = (freqs >= 4000) & (freqs <= sample_rate / 2)

        low_energy = float(np.sum(fft_vals[low_band]))
        mid_energy = float(np.sum(fft_vals[mid_band]))
        high_energy = float(np.sum(fft_vals[high_band]))

        # Temporal envelope rise time and crest factor
        abs_env = np.abs(norm_samples)
        max_idx = int(np.argmax(abs_env))
        rise_time_ms = (max_idx / float(sample_rate)) * 1000.0
        crest_factor_db = max(0.0, peak_db - rms_db)

        return {
            "rms_db": rms_db,
            "peak_db": peak_db,
            "crest_factor_db": crest_factor_db,
            "peak_freq": peak_freq,
            "spectral_centroid": centroid,
            "low_ratio": low_energy / total_energy,
            "mid_ratio": mid_energy / total_energy,
            "high_ratio": high_energy / total_energy,
            "rise_time_ms": rise_time_ms,
        }


class AcousticClassifier:
    """Rule & feature-based inference classifier for acoustic safety anomalies."""

    @staticmethod
    def classify(
        features: dict[str, float],
        detect_gunshot: bool = True,
        detect_glass_break: bool = True,
        detect_alarm: bool = True,
        detect_screaming: bool = True,
        min_confidence: float = 0.75,
    ) -> list[dict[str, Any]]:
        """
        Classify extracted audio features into potential threat classes.
        """
        detections: list[dict[str, Any]] = []
        db = features["rms_db"]
        peak_db = features.get("peak_db", db)
        crest_db = features.get("crest_factor_db", 0.0)
        centroid = features["spectral_centroid"]
        high_ratio = features["high_ratio"]
        mid_ratio = features["mid_ratio"]
        rise_ms = features["rise_time_ms"]
        peak_f = features["peak_freq"]

        # 1. Glass Break: High frequency harmonic shatter (>4kHz resonance peak)
        if detect_glass_break and high_ratio > 0.40 and centroid > 3800.0 and peak_f >= 3500.0 and peak_db > 65.0:
            confidence = min(0.98, 0.75 + high_ratio * 0.20 + (centroid / 10000.0) * 0.05)
            if confidence >= min_confidence:
                detections.append(
                    {
                        "anomaly_type": "glass_break",
                        "confidence": confidence,
                        "decibel_level": peak_db,
                        "description": "High-frequency glass shatter acoustic resonance detected.",
                    }
                )

        # 2. Gunshot: Extreme peak dB transient shockwave (<35ms rise, high crest factor) with low/mid explosion peak (<3500Hz)
        if detect_gunshot and peak_db > 84.0 and rise_ms < 35.0 and crest_db >= 5.0 and peak_f < 3500.0:
            confidence = min(0.99, 0.78 + (peak_db - 84.0) * 0.01 + (1.0 - min(1.0, rise_ms / 35.0)) * 0.12)
            if confidence >= min_confidence and not any(d["anomaly_type"] == "glass_break" for d in detections):
                detections.append(
                    {
                        "anomaly_type": "gunshot",
                        "confidence": confidence,
                        "decibel_level": peak_db,
                        "description": "High-amplitude acoustic impulse shockwave detected.",
                    }
                )

        # 3. Alarm Siren: Continuous tonal peak (800Hz - 2500Hz) with steady energy
        if detect_alarm and 700.0 <= peak_f <= 2800.0 and mid_ratio > 0.45 and db > 55.0 and crest_db < 6.0:
            confidence = min(0.97, 0.75 + mid_ratio * 0.20)
            if confidence >= min_confidence and not detections:
                detections.append(
                    {
                        "anomaly_type": "alarm",
                        "confidence": confidence,
                        "decibel_level": db,
                        "description": "Continuous industrial/fire tonal siren pattern detected.",
                    }
                )

        # 4. Screaming / Human Distress: High human voice formant energy (1.2kHz - 3.5kHz)
        if detect_screaming and 1200.0 <= centroid <= 3600.0 and mid_ratio > 0.50 and db > 70.0:
            if not any(d["anomaly_type"] == "alarm" for d in detections):
                confidence = min(0.95, 0.68 + mid_ratio * 0.20 + (db / 100.0) * 0.1)
                if confidence >= min_confidence:
                    detections.append(
                        {
                            "anomaly_type": "screaming",
                            "confidence": confidence,
                            "decibel_level": db,
                            "description": "Elevated human voice distress vocalization detected.",
                        }
                    )

        return detections


class AcousticDetectorService:
    """Top-level service for stream audio processing and anomaly logging."""

    @classmethod
    def analyze_pcm_buffer(
        cls,
        raw_bytes: bytes,
        sample_rate: int = 16000,
        detect_gunshot: bool = True,
        detect_glass_break: bool = True,
        detect_alarm: bool = True,
        detect_screaming: bool = True,
        min_confidence: float = 0.70,
    ) -> list[dict[str, Any]]:
        """Process 16-bit mono PCM bytes and evaluate threat classes."""
        if np is None or len(raw_bytes) < 32:
            return []

        samples = np.frombuffer(raw_bytes, dtype=np.int16)
        features = AcousticFeatureExtractor.extract_features(samples, sample_rate)

        return AcousticClassifier.classify(
            features=features,
            detect_gunshot=detect_gunshot,
            detect_glass_break=detect_glass_break,
            detect_alarm=detect_alarm,
            detect_screaming=detect_screaming,
            min_confidence=min_confidence,
        )


global_acoustic_detector = AcousticDetectorService()
