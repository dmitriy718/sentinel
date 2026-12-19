"""Lossless GOP Provenance, Forward-Secure TPM/RoT KeyVault & Detached Quorum Attestation (`E4`)."""

from __future__ import annotations

import importlib
from typing import Any

_SUBMODULE_EXPORTS: dict[str, str] = {
    "ChainedGOPStream": "sentinel.provenance.gop_ring",
    "GOPChainVerification": "sentinel.provenance.gop_ring",
    "GOPRingBuffer": "sentinel.provenance.gop_ring",
    "GOPSegment": "sentinel.provenance.gop_ring",
    "inject_gop_sei_chain": "sentinel.provenance.gop_ring",
    "parse_annexb_nals": "sentinel.provenance.gop_ring",
    "remux_annexb_lossless": "sentinel.provenance.gop_ring",
    "verify_gop_sei_chain": "sentinel.provenance.gop_ring",
    "EpochPublicRecord": "sentinel.provenance.key_vault",
    "ExternalSecretWrapProvider": "sentinel.provenance.key_vault",
    "HostBoundSoftwareWrapProvider": "sentinel.provenance.key_vault",
    "KeyVault": "sentinel.provenance.key_vault",
    "KeyVaultError": "sentinel.provenance.key_vault",
    "TPM2WrapProvider": "sentinel.provenance.key_vault",
    "TenantKeyShreddedError": "sentinel.provenance.key_vault",
    "VaultWrapProvider": "sentinel.provenance.key_vault",
    "crypto_shred_tenant_kek": "sentinel.provenance.key_vault",
    "derive_tenant_kek_from_salt": "sentinel.provenance.key_vault",
    "ensure_tenant_kek": "sentinel.provenance.key_vault",
    "probe_tpm2_capability": "sentinel.provenance.key_vault",
    "select_default_wrap_provider": "sentinel.provenance.key_vault",
    "sync_vault_epochs_to_db": "sentinel.provenance.key_vault",
    "unwrap_tenant_dek": "sentinel.provenance.key_vault",
    "wrap_tenant_dek": "sentinel.provenance.key_vault",
    "zeroize_bytearray": "sentinel.provenance.key_vault",
    "PROVENANCE_TABLES": "sentinel.provenance.models",
    "DetachedApprovalSignature": "sentinel.provenance.models",
    "OwnerApprovalKey": "sentinel.provenance.models",
    "ProvenanceReceipt": "sentinel.provenance.models",
    "RatchetEpochPublicKey": "sentinel.provenance.models",
    "TenantKeyEpoch": "sentinel.provenance.models",
    "ensure_provenance_tables": "sentinel.provenance.models",
    "compute_approval_canonical_digest": "sentinel.provenance.quorum_sig",
    "record_detached_approval_signature": "sentinel.provenance.quorum_sig",
    "register_owner_approval_key": "sentinel.provenance.quorum_sig",
    "seal_provenance_receipt": "sentinel.provenance.quorum_sig",
    "verify_owner_detached_signature": "sentinel.provenance.quorum_sig",
    "verify_provenance_receipt": "sentinel.provenance.quorum_sig",
    "verify_request_approval_signatures": "sentinel.provenance.quorum_sig",
    "EvidenceVerificationReport": "sentinel.provenance.verifier",
    "package_evidence_bundle": "sentinel.provenance.verifier",
    "verify_evidence_bundle": "sentinel.provenance.verifier",
}

__all__ = sorted(_SUBMODULE_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    module_name = _SUBMODULE_EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod = importlib.import_module(module_name)
    val = getattr(mod, name)
    globals()[name] = val
    return val
