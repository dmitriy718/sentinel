"""Tests for Sentinel Phase 1 AVX-512 vectorized vector search & integrations."""

from __future__ import annotations

import numpy as np

from sentinel.faces.matching import Gallery, Identity
from sentinel.services.nl_search import search_embeddings
from sentinel.services.reid import CrossCameraTracker
from sentinel.utils.vector_search import VectorMatrixIndex, cosine_similarity_batch, l2_normalize_vec


def test_vector_matrix_index_matches_exact_bruteforce():
    rng = np.random.default_rng(42)
    vecs = [rng.normal(size=512).astype(np.float32) for _ in range(120)]
    q = l2_normalize_vec(rng.normal(size=512).astype(np.float32))
    idx = VectorMatrixIndex(vecs)

    hits = idx.top_k(q, k=10)
    brute = sorted(
        ((i, float(np.dot(l2_normalize_vec(v), q))) for i, v in enumerate(vecs)),
        key=lambda x: x[1],
        reverse=True,
    )[:10]
    assert [i for i, _ in hits] == [i for i, _ in brute]
    assert np.allclose([s for _, s in hits], [s for _, s in brute], atol=1e-5)

    batch = cosine_similarity_batch(q, np.stack(vecs, axis=0))
    assert np.allclose(batch, [float(np.dot(l2_normalize_vec(v), q)) for v in vecs], atol=1e-5)


def test_gallery_vectorized_match_and_suppression():
    rng = np.random.default_rng(7)
    base_a = l2_normalize_vec(rng.normal(size=512).astype(np.float32))
    base_b = l2_normalize_vec(rng.normal(size=512).astype(np.float32))
    sup = l2_normalize_vec(rng.normal(size=512).astype(np.float32))

    gallery = Gallery(
        identities=[
            Identity(1, [base_a, l2_normalize_vec(base_a + 0.05 * rng.normal(size=512).astype(np.float32))]),
            Identity(2, [base_b]),
        ],
        suppression=[sup],
        version=1,
    )
    res = gallery.match(l2_normalize_vec(base_a + 0.01 * rng.normal(size=512).astype(np.float32)))
    assert res.kind == "candidate"
    assert res.identity_id == 1
    assert res.top1 > 0.9

    assert gallery.is_suppressed(sup) is True
    assert gallery.is_suppressed(base_b) is False


def test_nl_search_and_reid_vectorized():
    rng = np.random.default_rng(9)
    q = l2_normalize_vec(rng.normal(size=512).astype(np.float32))
    v1 = l2_normalize_vec(q * 0.95 + 0.05 * rng.normal(size=512).astype(np.float32))
    v2 = l2_normalize_vec(rng.normal(size=512).astype(np.float32))

    hits = search_embeddings(
        q,
        [(10, v2.astype(np.float32).tobytes()), (20, v1.astype(np.float32).tobytes())],
        top_k=5,
        min_similarity=0.5,
    )
    assert hits and hits[0][0] == 20 and hits[0][1] > 0.6
    assert abs(hits[0][1] - float(np.dot(q, v1))) < 1e-5

    reg = CrossCameraTracker()
    t1, is_new1, _ = reg.process_detection(tenant_id=1, camera_id=1, label="person", image_crop=None, feature_vector=v1)
    assert is_new1 is True
    t2, is_new2, _ = reg.process_detection(tenant_id=1, camera_id=2, label="person", image_crop=None, feature_vector=v2)
    assert is_new2 is True and t2.global_id != t1.global_id
    matches = reg.match_feature(tenant_id=1, query_vector=q, label="person", top_k=3)
    assert len(matches) == 2 and matches[0]["global_id"] == t1.global_id
