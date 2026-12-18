"""Fast CPU-vectorized (AVX2/AVX-512 BLAS + optional HNSW) similarity helpers.

All neural inference remains strictly on GPU; this module accelerates post-inference
vector matching (face gallery lookup, cross-camera Re-ID, NL frame search) on host
CPUs to avoid PCIe H2D transfer overhead at edge/commercial gallery sizes.
"""

from __future__ import annotations

import math
from typing import Any

try:
    import numpy as np
except ImportError:  # pragma: no cover - slim test/core edge case
    np = None  # type: ignore[assignment]

try:
    from usearch.index import Index as UsearchIndex  # type: ignore[import-not-found]
except ImportError:
    UsearchIndex = None

_HNSW_MIN_ROWS = 2000


def l2_normalize_vec(vec: Any) -> Any:
    """Return a unit-length ``float32`` numpy array (or list if numpy unavailable)."""
    if np is None:
        vals = [float(x) for x in vec]
        norm = math.sqrt(sum(x * x for x in vals))
        return [x / norm for x in vals] if norm > 1e-12 else vals
    arr = np.asarray(vec, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(arr))
    if norm > 1e-12:
        return np.ascontiguousarray(arr / norm, dtype=np.float32)
    return np.ascontiguousarray(arr, dtype=np.float32)


def cosine_similarity_pair(a: Any, b: Any) -> float:
    """Compute bounded cosine similarity in ``[-1.0, 1.0]`` between two 1-D vectors."""
    if a is None or b is None:
        return 0.0
    if np is not None and isinstance(a, np.ndarray) and isinstance(b, np.ndarray):
        min_len = min(int(a.shape[0]), int(b.shape[0]))
        if min_len == 0:
            return 0.0
        va = np.asarray(a[:min_len], dtype=np.float32)
        vb = np.asarray(b[:min_len], dtype=np.float32)
        na = float(np.linalg.norm(va))
        nb = float(np.linalg.norm(vb))
        if na <= 1e-12 or nb <= 1e-12:
            return 0.0
        return float(max(-1.0, min(1.0, float(np.dot(va, vb)) / (na * nb))))
    try:
        min_len = min(len(a), len(b))
        if min_len == 0:
            return 0.0
        dot = sum(float(x) * float(y) for x, y in zip(a[:min_len], b[:min_len]))
        sa = sum(float(x) * float(x) for x in a[:min_len])
        sb = sum(float(y) * float(y) for y in b[:min_len])
        if sa <= 1e-12 or sb <= 1e-12:
            return 0.0
        return max(-1.0, min(1.0, dot / (math.sqrt(sa) * math.sqrt(sb))))
    except Exception:
        return 0.0


def cosine_similarity_batch(query: Any, matrix: Any, *, normalized: bool = False) -> list[float] | Any:
    """Score one query vector against all rows of ``matrix`` in a single BLAS call."""
    if np is None:
        q_list = list(query)
        return [cosine_similarity_pair(q_list, row) for row in matrix]
    if matrix is None:
        return np.empty(0, dtype=np.float32)
    mat = np.asarray(matrix, dtype=np.float32)
    if mat.ndim != 2 or mat.shape[0] == 0:
        return np.empty(0, dtype=np.float32)
    q = np.asarray(query, dtype=np.float32).reshape(-1)
    if q.shape[0] != mat.shape[1]:
        dim = min(q.shape[0], mat.shape[1])
        q = q[:dim]
        mat = mat[:, :dim]
    q_norm = q if normalized else l2_normalize_vec(q)
    if not normalized:
        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        safe = np.where(norms > 1e-12, norms, 1.0)
        mat = mat / safe
        zero_rows = (norms.reshape(-1) <= 1e-12)
        scores = np.ascontiguousarray(mat, dtype=np.float32) @ q_norm
        if zero_rows.any():
            scores = np.where(zero_rows, 0.0, scores)
        return np.clip(scores, -1.0, 1.0)
    return np.clip(np.ascontiguousarray(mat, dtype=np.float32) @ q_norm, -1.0, 1.0)


class VectorMatrixIndex:
    """Contiguous L2-normalized float32 matrix with segment max-reduce & optional HNSW."""

    def __init__(self, vectors: list[Any], group_indices: list[int] | None = None) -> None:
        self.dim: int = 0
        self.count: int = 0
        self._matrix: Any = None
        self._group_ids: Any = None
        self._hnsw: Any = None
        if np is None or not vectors:
            return
        normed = [l2_normalize_vec(v) for v in vectors]
        dim = int(normed[0].shape[0])
        if dim == 0 or any(int(v.shape[0]) != dim for v in normed):
            raise ValueError("VectorMatrixIndex requires non-empty uniform vector dimensions")
        self.dim = dim
        self.count = len(normed)
        self._matrix = np.ascontiguousarray(np.vstack(normed), dtype=np.float32)
        if group_indices is not None:
            self._group_ids = np.asarray(group_indices, dtype=np.int32)
        if UsearchIndex is not None and self.count >= _HNSW_MIN_ROWS:
            idx = UsearchIndex(ndim=dim, metric="cos")
            idx.add(np.arange(self.count, dtype=np.uint64), self._matrix)
            self._hnsw = idx

    def scores(self, query_unit: Any) -> Any:
        """Return exact cosine similarities against all rows (BLAS gemv)."""
        if np is None or self._matrix is None or self.count == 0:
            return np.empty(0, dtype=np.float32) if np is not None else []
        q = np.asarray(query_unit, dtype=np.float32).reshape(-1)
        if q.shape[0] != self.dim:
            return None
        return np.clip(self._matrix @ q, -1.0, 1.0)

    def top_k(self, query_unit: Any, k: int = 20) -> list[tuple[int, float]]:
        """Return top-k ``(row_index, similarity)`` using HNSW when >= 2000 rows else BLAS."""
        if np is None or self._matrix is None or self.count == 0 or k <= 0:
            return []
        q = np.asarray(query_unit, dtype=np.float32).reshape(-1)
        if q.shape[0] != self.dim:
            return []
        limit = min(k, self.count)
        if self._hnsw is not None:
            matches = self._hnsw.search(q, limit)
            return [(int(key), max(-1.0, min(1.0, 1.0 - float(dist)))) for key, dist in zip(matches.keys, matches.distances)]
        sc = np.clip(self._matrix @ q, -1.0, 1.0)
        if limit == self.count:
            order = np.argsort(-sc)
        else:
            part = np.argpartition(-sc, limit - 1)[:limit]
            order = part[np.argsort(-sc[part])]
        return [(int(idx), float(sc[idx])) for idx in order]

    def group_max_scores(self, query_unit: Any, num_groups: int) -> Any:
        """Return per-group maximum cosine similarity via C-level ``np.maximum.at``."""
        if np is None or self._matrix is None or self._group_ids is None or self.count == 0:
            return None
        sc = self.scores(query_unit)
        if sc is None:
            return None
        group_scores = np.full(num_groups, -2.0, dtype=np.float32)
        np.maximum.at(group_scores, self._group_ids, sc)
        return group_scores
