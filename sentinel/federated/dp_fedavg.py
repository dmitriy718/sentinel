"""DP-FedAvg coordinator over non-biometric kinematic pattern gradients (F4.15).

Zero face embeddings, crops, images, or track IDs may ever enter this module.
Every scalar delta key must belong strictly to ``sentinel.patterns.catalog.FEATURE_ALLOWLIST``.

Privacy accounting model (documented explicitly):
- Mechanism: Gaussian noise added to coordinate-wise aggregate of L2-clipped
  per-site gradient vectors (``||delta_i||_2 <= clip_norm``).
- Adjacency definition: site-level single-update adjacency (adding or removing
  one participating site's clipped update changes the unweighted mean over ``n``
  sites by at most ``clip_norm / n`` in L2 norm; replacement adjacency has L2
  sensitivity ``2 * clip_norm / n``). When ``byzantine_trim_fraction > 0``,
  coordinate-wise trimming acts as a heuristic Byzantine outlier filter rather
  than a tight Rényi-DP sensitivity bound.
- Composition: conservative basic sequential additive composition
  (``cumulative_epsilon = sum(round_epsilon)`` where each round uses the
  standard analytical Gaussian bound ``sqrt(2 * ln(1.25 / delta)) / sigma``).
  Authoritative multi-round accounting is persisted transactionally in the DB
  (``DPPrivacyAccountant``), never solely in process memory.
"""

from __future__ import annotations

import base64
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import hashlib
import json
import math
import threading
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
    load_pem_private_key,
    load_pem_public_key,
)
import numpy as np

from sentinel.patterns.catalog import FEATURE_ALLOWLIST

SORTED_ALLOWLIST: tuple[str, ...] = tuple(sorted(FEATURE_ALLOWLIST))
_FEAT_INDEX: dict[str, int] = {name: i for i, name in enumerate(SORTED_ALLOWLIST)}
SITE_UPDATE_DOMAIN = "sentinel.federated.dp_fedavg.site_update.v1"


class SiteAuthenticationError(ValueError):
    """Raised when a federated site update fails enrollment or Ed25519 verification."""


class NonceMismatchError(SiteAuthenticationError):
    """Raised when a federated site update does not match the active round nonce."""


def load_ed25519_public_key(
    public_key_pem: bytes | str | Ed25519PublicKey,
) -> Ed25519PublicKey:
    """Parse and validate a real Ed25519 SPKI PEM public key."""
    if isinstance(public_key_pem, Ed25519PublicKey):
        return public_key_pem
    pem_bytes = (
        public_key_pem.encode("utf-8")
        if isinstance(public_key_pem, str)
        else bytes(public_key_pem)
    )
    try:
        loaded = load_pem_public_key(pem_bytes)
    except Exception as exc:
        raise ValueError(f"Invalid Ed25519 public key PEM: {exc}") from exc
    if not isinstance(loaded, Ed25519PublicKey):
        raise ValueError(f"Expected Ed25519 public key, got {type(loaded).__name__}")
    return loaded


def load_ed25519_private_key(
    private_key_pem: bytes | str | Ed25519PrivateKey,
) -> Ed25519PrivateKey:
    """Parse and validate an Ed25519 private key."""
    if isinstance(private_key_pem, Ed25519PrivateKey):
        return private_key_pem
    pem_bytes = (
        private_key_pem.encode("utf-8")
        if isinstance(private_key_pem, str)
        else bytes(private_key_pem)
    )
    try:
        loaded = load_pem_private_key(pem_bytes, password=None)
    except Exception as exc:
        raise ValueError(f"Invalid Ed25519 private key PEM: {exc}") from exc
    if not isinstance(loaded, Ed25519PrivateKey):
        raise ValueError(f"Expected Ed25519 private key, got {type(loaded).__name__}")
    return loaded


def canonical_ed25519_public_key_pem(
    public_key_pem: bytes | str | Ed25519PublicKey,
) -> str:
    """Return canonical UTF-8 SPKI PEM representation of an Ed25519 public key."""
    pub = load_ed25519_public_key(public_key_pem)
    return pub.public_bytes(
        encoding=Encoding.PEM,
        format=PublicFormat.SubjectPublicKeyInfo,
    ).decode("ascii")


def ed25519_public_key_fingerprint(
    public_key_pem: bytes | str | Ed25519PublicKey,
) -> str:
    """Return canonical SHA-256 hex fingerprint of an Ed25519 public key SPKI PEM."""
    canonical_pem = canonical_ed25519_public_key_pem(public_key_pem)
    return hashlib.sha256(canonical_pem.encode("ascii")).hexdigest()


def canonicalize_delta(delta: Mapping[str, float]) -> dict[str, float]:
    """Validate feature allowlist and finite numeric values and return sorted mapping."""
    canonical: dict[str, float] = {}
    for key in sorted(delta.keys()):
        if key not in _FEAT_INDEX:
            raise ValueError(f"Non-allowlisted feature forbidden in federated round: {key!r}")
        val = float(delta[key])
        if not math.isfinite(val):
            raise ValueError(f"Non-finite feature value for {key!r}")
        canonical[key] = val
    return canonical


def site_update_signing_payload(
    tenant_id: int,
    round_nonce: str,
    pattern: str,
    model_id: str,
    scorer_version: str,
    site_id: str,
    delta: Mapping[str, float] | None = None,
    *,
    delta_intercept: float | None = None,
    sample_count: int | None = None,
) -> bytes:
    """Build compact sorted-JSON UTF-8 preimage (``allow_nan=False``) for Ed25519 signing."""
    payload: dict[str, Any] = {
        "domain": SITE_UPDATE_DOMAIN,
        "tenant_id": int(tenant_id),
        "round_nonce": str(round_nonce),
        "pattern": str(pattern),
        "model_id": str(model_id),
        "scorer_version": str(scorer_version),
        "site_id": str(site_id),
    }
    if delta is not None:
        payload["delta"] = canonicalize_delta(delta)
    if delta_intercept is not None:
        intercept = float(delta_intercept)
        if not math.isfinite(intercept):
            raise ValueError("Non-finite delta_intercept in signing payload")
        payload["delta_intercept"] = intercept
    if sample_count is not None:
        payload["sample_count"] = int(sample_count)
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def sign_site_update(
    private_key: bytes | str | Ed25519PrivateKey,
    *,
    tenant_id: int,
    round_nonce: str,
    pattern: str,
    model_id: str,
    scorer_version: str,
    site_id: str,
    delta: Mapping[str, float] | None = None,
    delta_intercept: float | None = None,
    sample_count: int | None = None,
) -> str:
    """Sign a canonical site gradient update preimage with Ed25519 and return base64."""
    key = load_ed25519_private_key(private_key)
    preimage = site_update_signing_payload(
        tenant_id=tenant_id,
        round_nonce=round_nonce,
        pattern=pattern,
        model_id=model_id,
        scorer_version=scorer_version,
        site_id=site_id,
        delta=delta,
        delta_intercept=delta_intercept,
        sample_count=sample_count,
    )
    signature = key.sign(preimage)
    return base64.b64encode(signature).decode("ascii")


def verify_site_update_signature(
    public_key_pem: bytes | str | Ed25519PublicKey,
    *,
    signature_b64: str,
    tenant_id: int,
    round_nonce: str,
    pattern: str,
    model_id: str,
    scorer_version: str,
    site_id: str,
    delta: Mapping[str, float] | None = None,
    delta_intercept: float | None = None,
    sample_count: int | None = None,
) -> bool:
    """Verify a base64 Ed25519 signature against the canonical site update preimage."""
    if not signature_b64 or not isinstance(signature_b64, str):
        return False
    try:
        sig_bytes = base64.b64decode(signature_b64.encode("ascii"), validate=True)
    except Exception:
        return False
    if len(sig_bytes) != 64:
        return False
    try:
        pub = load_ed25519_public_key(public_key_pem)
        preimage = site_update_signing_payload(
            tenant_id=tenant_id,
            round_nonce=round_nonce,
            pattern=pattern,
            model_id=model_id,
            scorer_version=scorer_version,
            site_id=site_id,
            delta=delta,
            delta_intercept=delta_intercept,
            sample_count=sample_count,
        )
        pub.verify(sig_bytes, preimage)
    except (InvalidSignature, ValueError):
        return False
    return True


def clip_l2_vector(delta: Mapping[str, float], *, max_norm: float) -> np.ndarray:
    """Validate keys against ``FEATURE_ALLOWLIST`` and project onto L2 ball ``<= max_norm``."""
    vec = np.zeros(len(SORTED_ALLOWLIST), dtype=np.float64)
    for k, val in delta.items():
        if k not in _FEAT_INDEX:
            raise ValueError(f"Non-allowlisted feature forbidden in federated round: {k!r}")
        v = float(val)
        if not math.isfinite(v):
            raise ValueError(f"Non-finite feature value for {k!r}")
        vec[_FEAT_INDEX[k]] = v
    norm = float(np.linalg.norm(vec))
    if norm > max_norm > 0:
        vec = vec * (float(max_norm) / norm)
    return vec


def trimmed_mean_aggregate(
    vectors: Sequence[np.ndarray], *, trim_fraction: float = 0.2
) -> np.ndarray:
    """Byzantine-resilient coordinate-wise trimmed mean across client updates."""
    arr = np.stack([np.asarray(v, dtype=np.float64) for v in vectors], axis=0)
    n = arr.shape[0]
    k = int(math.floor(max(0.0, min(0.45, trim_fraction)) * n))
    if k == 0 or 2 * k >= n:
        return np.mean(arr, axis=0)
    sorted_vals = np.sort(arr, axis=0)
    return np.mean(sorted_vals[k : n - k], axis=0)


@dataclass(frozen=True)
class SiteGradientUpdate:
    site_id: str
    delta: Mapping[str, float]
    signature_b64: str | None = None
    round_nonce: str | None = None
    model_id: str = "sentinel-patterns-v4"
    scorer_version: str = "priors-2026-12-19"


@dataclass(frozen=True)
class DPRoundResult:
    pattern: str
    model_id: str
    scorer_version: str
    quorum_count: int
    epsilon_spent: float
    cumulative_epsilon: float
    delta_target: float
    aggregated_delta: dict[str, float]
    accounting: dict[str, Any] = field(default_factory=dict)


class DPFedAvgCoordinator:
    """Gaussian-mechanism DP-FedAvg aggregator with basic-composition privacy accounting."""

    def __init__(
        self,
        *,
        clip_norm: float = 1.0,
        noise_multiplier: float = 1.2,
        delta_target: float = 1e-5,
        max_epsilon_budget: float = 10.0,
        min_quorum: int = 3,
        seed: int | None = None,
        initial_cumulative_epsilon: float = 0.0,
    ) -> None:
        self.clip_norm = max(1e-3, float(clip_norm))
        self.noise_multiplier = max(0.1, float(noise_multiplier))
        self.delta_target = max(1e-12, min(0.1, float(delta_target)))
        self.max_epsilon_budget = max(0.05, float(max_epsilon_budget))
        self.min_quorum = max(2, int(min_quorum))
        self._rng = np.random.default_rng(seed)
        self._lock = threading.Lock()
        self.cumulative_epsilon = max(0.0, float(initial_cumulative_epsilon))

    @property
    def remaining_epsilon(self) -> float:
        return max(0.0, self.max_epsilon_budget - self.cumulative_epsilon)

    def round_epsilon(self) -> float:
        """Per-round Gaussian mechanism epsilon under basic sequential composition."""
        # Standard analytical Gaussian mechanism privacy step:
        # eps = sqrt(2 * ln(1.25 / delta)) / sigma
        sigma = self.noise_multiplier
        return math.sqrt(2.0 * math.log(1.25 / self.delta_target)) / sigma

    def _round_epsilon(self) -> float:
        return self.round_epsilon()

    def aggregate_round(
        self,
        *,
        pattern: str,
        model_id: str,
        scorer_version: str,
        updates: Sequence[SiteGradientUpdate],
        byzantine_trim_fraction: float = 0.15,
        tenant_id: int | None = None,
        expected_round_nonce: str | None = None,
        enrolled_site_keys: Mapping[str, str] | None = None,
    ) -> DPRoundResult:
        # 1. Reject blank or duplicate site_ids BEFORE counting quorum.
        seen_sites: set[str] = set()
        for update in updates:
            site_id = (update.site_id or "").strip()
            if not site_id:
                raise ValueError("Empty site_id in federated quorum")
            if site_id in seen_sites:
                raise ValueError(f"Duplicate site_id in federated quorum: {site_id!r}")
            seen_sites.add(site_id)

        # 2. Enforce minimum distinct-site quorum.
        if len(updates) < self.min_quorum:
            raise ValueError(
                f"Federated round requires quorum >= {self.min_quorum} sites (got {len(updates)})"
            )

        # 3. Authenticate every participant via Ed25519 when enrolled site keys are supplied.
        if enrolled_site_keys is not None:
            if tenant_id is None:
                raise ValueError("tenant_id is required when verifying enrolled site keys")
            if not expected_round_nonce:
                raise ValueError("expected_round_nonce is required when verifying enrolled site keys")
            for update in updates:
                site_id = update.site_id.strip()
                pub_pem = enrolled_site_keys.get(site_id)
                if not pub_pem:
                    raise SiteAuthenticationError(
                        f"Site {site_id!r} is not enrolled or has been revoked"
                    )
                if not update.signature_b64:
                    raise SiteAuthenticationError(
                        f"Missing Ed25519 signature for site {site_id!r}"
                    )
                if not update.round_nonce:
                    raise SiteAuthenticationError(
                        f"Missing round_nonce for site {site_id!r}"
                    )
                if update.round_nonce != expected_round_nonce:
                    raise NonceMismatchError(
                        f"Round nonce mismatch for site {site_id!r}"
                    )
                if not verify_site_update_signature(
                    pub_pem,
                    signature_b64=update.signature_b64,
                    tenant_id=tenant_id,
                    round_nonce=expected_round_nonce,
                    pattern=pattern,
                    model_id=model_id,
                    scorer_version=scorer_version,
                    site_id=site_id,
                    delta=update.delta,
                ):
                    raise SiteAuthenticationError(
                        f"Invalid Ed25519 signature for site {site_id!r}"
                    )

        round_eps = self.round_epsilon()

        # 4. Clip every participating site update deterministically before budget debit.
        clipped = [clip_l2_vector(u.delta, max_norm=self.clip_norm) for u in updates]
        base_agg = trimmed_mean_aggregate(clipped, trim_fraction=byzantine_trim_fraction)

        # 5. Enforce privacy budget fail-closed.
        with self._lock:
            if self.cumulative_epsilon + round_eps > self.max_epsilon_budget + 1e-9:
                raise RuntimeError(
                    f"Privacy budget exhausted ({self.cumulative_epsilon:.3f} + {round_eps:.3f} "
                    f"> {self.max_epsilon_budget:.3f})"
                )
            self.cumulative_epsilon += round_eps
            cum_eps = self.cumulative_epsilon

        noise_std = (self.noise_multiplier * self.clip_norm) / float(len(updates))
        noisy = base_agg + self._rng.normal(0.0, noise_std, size=base_agg.shape)
        out_dict = {
            SORTED_ALLOWLIST[i]: round(float(noisy[i]), 6)
            for i in range(len(SORTED_ALLOWLIST))
            if any(k == SORTED_ALLOWLIST[i] for u in updates for k in u.delta)
        }
        accounting = {
            "mechanism": "gaussian_basic_composition",
            "composition": "basic_sequential_additive",
            "adjacency_definition": "site_level_single_update_add_remove",
            "clip_norm": self.clip_norm,
            "noise_multiplier": self.noise_multiplier,
            "noise_std": round(noise_std, 6),
            "delta_target": self.delta_target,
            "quorum_count": len(updates),
            "byzantine_trim_fraction": byzantine_trim_fraction,
        }
        return DPRoundResult(
            pattern=pattern,
            model_id=model_id,
            scorer_version=scorer_version,
            quorum_count=len(updates),
            epsilon_spent=round(round_eps, 6),
            cumulative_epsilon=round(cum_eps, 6),
            delta_target=self.delta_target,
            aggregated_delta=out_dict,
            accounting=accounting,
        )
