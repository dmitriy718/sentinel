"""Tests for natural language search service — cosine similarity, embedding conversion, search."""

import numpy as np
import pytest

from sentinel.services.nl_search import (
    bytes_to_embedding,
    cosine_similarity,
    search_embeddings,
)


# --- cosine_similarity ---

def test_cosine_identical_vectors():
    v = np.array([1.0, 2.0, 3.0])
    assert cosine_similarity(v, v) == pytest.approx(1.0)


def test_cosine_orthogonal_vectors():
    a = np.array([1.0, 0.0])
    b = np.array([0.0, 1.0])
    assert cosine_similarity(a, b) == pytest.approx(0.0)


def test_cosine_opposite_vectors():
    a = np.array([1.0, 0.0])
    b = np.array([-1.0, 0.0])
    assert cosine_similarity(a, b) == pytest.approx(-1.0)


def test_cosine_zero_vector_guard():
    a = np.array([0.0, 0.0])
    b = np.array([1.0, 2.0])
    assert cosine_similarity(a, b) == 0.0


# --- bytes_to_embedding ---

def test_bytes_roundtrip():
    original = np.array([0.1, 0.2, 0.3], dtype=np.float32)
    raw = original.tobytes()
    restored = bytes_to_embedding(raw)
    np.testing.assert_array_almost_equal(restored, original)


def test_bytes_dtype_is_float32():
    raw = np.zeros(10, dtype=np.float32).tobytes()
    emb = bytes_to_embedding(raw)
    assert emb.dtype == np.float32


# --- search_embeddings ---

def test_search_sorted_results():
    query = np.array([1.0, 0.0, 0.0], dtype=np.float32)
    # close match, far match
    close = np.array([0.9, 0.1, 0.0], dtype=np.float32).tobytes()
    far = np.array([0.1, 0.9, 0.0], dtype=np.float32).tobytes()
    stored = [(1, far), (2, close)]
    results = search_embeddings(query, stored, top_k=10, min_similarity=0.0)
    assert results[0][0] == 2  # close match first


def test_search_top_k_limit():
    query = np.ones(3, dtype=np.float32)
    stored = [(i, np.random.randn(3).astype(np.float32).tobytes()) for i in range(20)]
    results = search_embeddings(query, stored, top_k=5, min_similarity=-1.0)
    assert len(results) <= 5


def test_search_min_similarity_filter():
    query = np.array([1.0, 0.0], dtype=np.float32)
    far = np.array([0.0, 1.0], dtype=np.float32).tobytes()  # similarity ~0
    stored = [(1, far)]
    results = search_embeddings(query, stored, top_k=10, min_similarity=0.5)
    assert len(results) == 0


def test_search_correct_ids_returned():
    query = np.array([1.0, 0.0], dtype=np.float32)
    match = np.array([1.0, 0.1], dtype=np.float32).tobytes()
    stored = [(42, match)]
    results = search_embeddings(query, stored, top_k=10, min_similarity=0.0)
    assert results[0][0] == 42


def test_search_empty_stored():
    query = np.ones(3, dtype=np.float32)
    results = search_embeddings(query, [], top_k=10, min_similarity=0.0)
    assert results == []
