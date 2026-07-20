"""Tests for face recognition service — embedding conversion, matching, availability."""

from unittest.mock import patch

import numpy as np
import pytest

from sentinel.services.face_recognition import (
    MATCH_THRESHOLD,
    bytes_to_embedding,
    cosine_similarity,
    embedding_to_bytes,
    is_available,
    match_face,
    model_status,
)
from sentinel.config import SentinelConfig


# --- embedding pack/unpack ---

def test_embedding_roundtrip():
    original = np.random.randn(512).astype(np.float32)
    packed = embedding_to_bytes(original)
    unpacked = bytes_to_embedding(packed)
    np.testing.assert_array_almost_equal(unpacked, original)


def test_embedding_dtype():
    emb = np.ones(512, dtype=np.float32)
    packed = embedding_to_bytes(emb)
    restored = bytes_to_embedding(packed)
    assert restored.dtype == np.float32


def test_embedding_length():
    emb = np.ones(512, dtype=np.float32)
    packed = embedding_to_bytes(emb)
    restored = bytes_to_embedding(packed)
    assert len(restored) == 512


# --- cosine_similarity ---

def test_cosine_identical():
    v = np.random.randn(512).astype(np.float32)
    assert cosine_similarity(v, v) == pytest.approx(1.0, abs=1e-5)


def test_cosine_zero_vector():
    zero = np.zeros(10, dtype=np.float32)
    other = np.ones(10, dtype=np.float32)
    assert cosine_similarity(zero, other) == 0.0


# --- match_face ---

def test_match_positive_above_threshold():
    query = np.random.randn(512).astype(np.float32)
    # Use same vector so similarity ~1.0
    known = [(1, "Alice", "employee", embedding_to_bytes(query), False)]
    fid, name, label, score, alert = match_face(query, known)
    assert fid == 1
    assert name == "Alice"
    assert score >= MATCH_THRESHOLD


def test_match_no_match_below_threshold():
    query = np.random.randn(512).astype(np.float32)
    # Use orthogonal-ish vector
    other = -query
    known = [(1, "Bob", "visitor", embedding_to_bytes(other), False)]
    fid, name, label, score, alert = match_face(query, known)
    assert fid is None
    assert name is None


def test_match_best_of_multiple():
    query = np.random.randn(512).astype(np.float32)
    close = query + np.random.randn(512).astype(np.float32) * 0.01  # very similar
    far = np.random.randn(512).astype(np.float32)  # random
    known = [
        (1, "Alice", "employee", embedding_to_bytes(far), False),
        (2, "Bob", "vip", embedding_to_bytes(close), True),
    ]
    fid, name, label, score, alert = match_face(query, known)
    assert fid == 2
    assert name == "Bob"


def test_match_alert_on_sight_flag():
    query = np.random.randn(512).astype(np.float32)
    known = [(1, "Banned", "banned", embedding_to_bytes(query), True)]
    fid, name, label, score, alert = match_face(query, known)
    assert alert is True


def test_match_empty_db():
    query = np.random.randn(512).astype(np.float32)
    fid, name, label, score, alert = match_face(query, [])
    assert fid is None
    assert name is None
    assert alert is False


# --- is_available ---

def test_is_available_success(tmp_path):
    model_dir = tmp_path / "insightface" / "models" / "buffalo_s"
    model_dir.mkdir(parents=True)
    (model_dir / "recognition.onnx").write_bytes(b"model")
    config = SentinelConfig(
        storage={"models_dir": str(tmp_path)},
        inference={"face_recognition_enabled": True},
    )
    with patch.dict("sys.modules", {"insightface": object()}):
        assert is_available(config) is True


def test_is_available_disabled(tmp_path):
    config = SentinelConfig(storage={"models_dir": str(tmp_path)})
    status = model_status(config)
    assert status["enabled"] is False
    assert status["available"] is False


def test_is_available_model_missing(tmp_path):
    config = SentinelConfig(
        storage={"models_dir": str(tmp_path)},
        inference={"face_recognition_enabled": True},
    )
    status = model_status(config)
    assert status["enabled"] is True
    assert status["available"] is False
    assert "not found" in status["reason"]
