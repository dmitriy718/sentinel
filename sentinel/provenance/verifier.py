"""Independent offline cryptographic verifier and packager for Sentinel evidence bundles.

Verifies a packaged evidence bundle (directory or ``.zip`` archive) completely
offline without querying any database or trusting any serialized ``valid`` /
``verified`` boolean:

1. Recomputes SHA-256 directly from the clip bytes and compares against the
   signed digest in ``receipt.json``.
2. Independently verifies the Ed25519 signature over ``receipt.json`` against a
   caller-pinned or bundle-provided public key PEM.
3. When ``merkle_proof.json`` and ``epoch_seal.json`` are present:
   - Recomputes the audit block hash from its header fields and ``payload_json``.
   - Verifies the RFC 6962 domain-separated Merkle inclusion proof of the
     recomputed block hash against ``epoch_seal.json["merkle_root"]``.
   - Independently verifies the Ed25519 signature over the canonical v2 epoch
     seal preimage binding ``(tenant_id, epoch_index, start_sequence,
     end_sequence, merkle_root)``.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
import hashlib
import hmac
import json
from pathlib import Path
from typing import Any, BinaryIO
import zipfile

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from sentinel.security.merkle_audit import (
    MerkleAuditEngine,
    MerkleTree,
    canonical_json,
    compute_block_hash,
)

_METADATA_FILENAMES = frozenset(
    {
        "receipt.json",
        "merkle_proof.json",
        "epoch_seal.json",
        "public_key.pem",
        "manifest.json",
    }
)
_MEDIA_EXTENSIONS = frozenset(
    {".mp4", ".mkv", ".ts", ".h264", ".h265", ".hevc", ".mov", ".avi", ".bin"}
)
_REPRODUCIBLE_ZIP_DATE = (2026, 1, 1, 0, 0, 0)
_MAX_BUNDLE_ENTRY_BYTES = 256 * 1024 * 1024
_MAX_BUNDLE_TOTAL_BYTES = 1024 * 1024 * 1024


@dataclass(frozen=True)
class EvidenceVerificationReport:
    """Structured result from offline evidence bundle verification."""

    valid: bool
    clip_sha256_valid: bool
    receipt_signature_valid: bool
    block_hash_valid: bool | None
    merkle_inclusion_valid: bool | None
    seal_signature_valid: bool | None
    errors: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize report into a JSON-friendly dictionary."""
        return {
            "valid": self.valid,
            "clip_sha256_valid": self.clip_sha256_valid,
            "receipt_signature_valid": self.receipt_signature_valid,
            "block_hash_valid": self.block_hash_valid,
            "merkle_inclusion_valid": self.merkle_inclusion_valid,
            "seal_signature_valid": self.seal_signature_valid,
            "errors": list(self.errors),
            "details": dict(self.details),
        }


def _is_hex64(value: Any) -> bool:
    if not isinstance(value, str) or len(value) != 64:
        return False
    try:
        int(value, 16)
        return True
    except ValueError:
        return False


def _b64decode_strict(value: str) -> bytes:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("Empty base64 signature")
    return base64.b64decode(cleaned, validate=True)


def _sha256_stream(stream: BinaryIO, *, max_bytes: int | None = None) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    while True:
        chunk = stream.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if max_bytes is not None and total > max_bytes:
            raise ValueError(f"Bundle member exceeds maximum allowed size ({max_bytes} bytes)")
        digest.update(chunk)
    return digest.hexdigest(), total


def _load_ed25519_public_key(pem: bytes | str) -> tuple[ed25519.Ed25519PublicKey, str]:
    pem_bytes = pem.encode("utf-8") if isinstance(pem, str) else bytes(pem)
    loaded = serialization.load_pem_public_key(pem_bytes)
    if not isinstance(loaded, ed25519.Ed25519PublicKey):
        raise ValueError("Public key is not an Ed25519 key")
    normalized_pem = loaded.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    fingerprint = hashlib.sha256(normalized_pem.encode("utf-8")).hexdigest()
    return loaded, fingerprint


class _BundleReader:
    """Read-only abstraction over a directory or ``.zip`` evidence bundle."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._zf: zipfile.ZipFile | None = None
        self._files: dict[str, str | Path] = {}
        self._is_zip = False

    def __enter__(self) -> _BundleReader:
        if not self.path.exists():
            raise FileNotFoundError(f"Evidence bundle not found: {self.path}")
        if self.path.is_dir():
            for child in sorted(self.path.iterdir()):
                if child.is_file():
                    self._files[child.name] = child
            return self
        if self.path.is_file() and zipfile.is_zipfile(self.path):
            if self.path.stat().st_size > _MAX_BUNDLE_TOTAL_BYTES:
                raise ValueError(
                    f"Evidence bundle zip exceeds safety limit ({_MAX_BUNDLE_TOTAL_BYTES} bytes)"
                )
            self._is_zip = True
            self._zf = zipfile.ZipFile(self.path, "r")
            raw_entries: list[str] = []
            total_declared = 0
            for info in self._zf.infolist():
                if info.is_dir():
                    continue
                name = info.filename
                if name.startswith("/") or name.startswith("\\"):
                    raise ValueError(f"Unsafe absolute path in zip archive: {name!r}")
                parts = Path(name).parts
                if ".." in parts:
                    raise ValueError(f"Unsafe path traversal entry in zip archive: {name!r}")
                if info.file_size < 0 or info.file_size > _MAX_BUNDLE_ENTRY_BYTES:
                    raise ValueError(f"Zip member exceeds size cap: {name!r}")
                total_declared += info.file_size
                if total_declared > _MAX_BUNDLE_TOTAL_BYTES:
                    raise ValueError("Total uncompressed zip size exceeds safety limit")
                raw_entries.append(name)

            # Support either archive root layout or a single top-level wrapper directory
            top_dirs = {Path(n).parts[0] for n in raw_entries if len(Path(n).parts) >= 2}
            all_nested = bool(raw_entries) and all(len(Path(n).parts) == 2 for n in raw_entries)
            strip_prefix = len(top_dirs) == 1 and all_nested
            for name in sorted(raw_entries):
                parts = Path(name).parts
                if strip_prefix:
                    rel = parts[1]
                elif len(parts) == 1:
                    rel = parts[0]
                else:
                    rel = "/".join(parts)
                if rel in self._files:
                    raise ValueError(f"Duplicate bundle member: {rel!r}")
                self._files[rel] = name
            return self
        raise ValueError(f"Evidence bundle must be a directory or .zip archive: {self.path}")

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._zf is not None:
            self._zf.close()
            self._zf = None

    def list_members(self) -> list[str]:
        return sorted(self._files.keys())

    def has(self, name: str) -> bool:
        return name in self._files

    def read_bytes(self, name: str, *, max_bytes: int = _MAX_BUNDLE_ENTRY_BYTES) -> bytes:
        ref = self._files[name]
        if self._zf is not None:
            assert isinstance(ref, str)
            chunks: list[bytes] = []
            total = 0
            with self._zf.open(ref, "r") as handle:
                while True:
                    chunk = handle.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError(f"Zip member {name!r} exceeds size cap ({max_bytes} bytes)")
                    chunks.append(chunk)
            return b"".join(chunks)
        assert isinstance(ref, Path)
        if ref.stat().st_size > max_bytes:
            raise ValueError(f"Bundle member {name!r} exceeds size cap ({max_bytes} bytes)")
        return ref.read_bytes()

    def sha256_member(self, name: str) -> tuple[str, int]:
        ref = self._files[name]
        if self._zf is not None:
            assert isinstance(ref, str)
            with self._zf.open(ref, "r") as handle:
                return _sha256_stream(handle, max_bytes=_MAX_BUNDLE_TOTAL_BYTES)
        assert isinstance(ref, Path)
        with ref.open("rb") as handle:
            return _sha256_stream(handle, max_bytes=_MAX_BUNDLE_TOTAL_BYTES)


def _find_clip_member(reader: _BundleReader, receipt: dict[str, Any]) -> tuple[str | None, str | None]:
    """Locate the video/evidence clip file inside the bundle."""
    candidate_names: list[str] = []
    for key in ("clip_filename", "clip_file", "clip_path"):
        val = receipt.get(key)
        if isinstance(val, str) and val.strip():
            candidate_names.append(Path(val.strip()).name)
    canonical_payload = receipt.get("canonical_payload")
    if isinstance(canonical_payload, dict):
        for key in ("clip_filename", "clip_file", "clip_path"):
            val = canonical_payload.get(key)
            if isinstance(val, str) and val.strip():
                candidate_names.append(Path(val.strip()).name)
    evidence_obj = receipt.get("evidence")
    if isinstance(evidence_obj, dict):
        meta = evidence_obj.get("metadata")
        if isinstance(meta, dict):
            for key in ("clip_filename", "clip_file", "clip_path"):
                val = meta.get(key)
                if isinstance(val, str) and val.strip():
                    candidate_names.append(Path(val.strip()).name)

    for cname in candidate_names:
        if reader.has(cname):
            return cname, None

    non_meta = [m for m in reader.list_members() if Path(m).name not in _METADATA_FILENAMES]
    if len(non_meta) == 1:
        return non_meta[0], None
    media_candidates = [m for m in non_meta if Path(m).suffix.lower() in _MEDIA_EXTENSIONS]
    if len(media_candidates) == 1:
        return media_candidates[0], None
    if not non_meta:
        return None, "Evidence bundle does not contain a clip file"
    return (
        None,
        f"Ambiguous clip file in evidence bundle ({len(non_meta)} candidates: {non_meta}); "
        "specify clip_filename in receipt.json",
    )


def _extract_receipt_digest_and_signing_material(
    receipt: dict[str, Any],
) -> tuple[str | None, bytes | None, str | None, str | None, str, list[str]]:
    """Parse supported Sentinel receipt formats without trusting any status boolean.

    Returns ``(expected_sha256, signed_bytes, signature_b64, expected_fingerprint,
    receipt_format, errors)``.
    """
    errors: list[str] = []

    # Format A: Sentinel ProvenanceReceipt export (`canonical_payload` + `signature_b64`)
    if isinstance(receipt.get("canonical_payload"), dict):
        payload = receipt["canonical_payload"]
        expected_sha = payload.get("clip_sha256") or payload.get("sha256")
        top_sha = receipt.get("clip_sha256") or receipt.get("sha256")
        if (
            isinstance(expected_sha, str)
            and isinstance(top_sha, str)
            and expected_sha.lower() != top_sha.lower()
        ):
            errors.append(
                "Receipt top-level clip_sha256 diverges from canonical_payload.clip_sha256"
            )
        # Ensure top-level provenance bindings (when present) match signed canonical_payload
        for col in (
            "tenant_id",
            "camera_id",
            "epoch_id",
            "public_key_fingerprint",
            "gop_merkle_root",
            "sei_chain_head",
        ):
            if col in receipt and col in payload:
                rval = receipt[col]
                pval = payload[col]
                if isinstance(rval, str) and isinstance(pval, str) and col in {
                    "gop_merkle_root",
                    "sei_chain_head",
                }:
                    if rval.lower() != pval.lower():
                        errors.append(f"Receipt column {col!r} diverges from canonical_payload")
                elif rval != pval:
                    errors.append(f"Receipt column {col!r} diverges from canonical_payload")

        sig_b64 = receipt.get("signature_b64") or receipt.get("signature_base64")
        fp = payload.get("public_key_fingerprint") or receipt.get("public_key_fingerprint")
        signed_bytes = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return (
            str(expected_sha).lower() if isinstance(expected_sha, str) else None,
            signed_bytes,
            sig_b64 if isinstance(sig_b64, str) else None,
            fp if isinstance(fp, str) and fp else None,
            "provenance_receipt_v1",
            errors,
        )

    # Format B: EvidenceSigner manifest (`evidence` + `signature`)
    if isinstance(receipt.get("evidence"), dict) and isinstance(receipt.get("signature"), dict):
        evidence = receipt["evidence"]
        sig_block = receipt["signature"]
        expected_sha = (
            evidence.get("payload_sha256")
            or evidence.get("clip_sha256")
            or evidence.get("sha256")
        )
        sig_b64 = sig_block.get("signature_base64") or sig_block.get("signature_b64")
        fp = evidence.get("public_key_fingerprint")
        signed_bytes = json.dumps(evidence, sort_keys=True).encode("utf-8")
        return (
            str(expected_sha).lower() if isinstance(expected_sha, str) else None,
            signed_bytes,
            sig_b64 if isinstance(sig_b64, str) else None,
            fp if isinstance(fp, str) and fp else None,
            "evidence_manifest_v1",
            errors,
        )

    # Format C: Flat signed receipt JSON (`clip_sha256`/`sha256` + `signature_b64`/`signature_base64`)
    expected_sha = receipt.get("clip_sha256") or receipt.get("sha256")
    sig_b64 = receipt.get("signature_b64") or receipt.get("signature_base64")
    fp = receipt.get("public_key_fingerprint")
    unsigned_fields = {
        k: v
        for k, v in receipt.items()
        if k not in {"signature_b64", "signature_base64", "signature", "verified", "valid"}
    }
    signed_bytes = canonical_json(unsigned_fields).encode("utf-8")
    return (
        str(expected_sha).lower() if isinstance(expected_sha, str) else None,
        signed_bytes,
        sig_b64 if isinstance(sig_b64, str) else None,
        fp if isinstance(fp, str) and fp else None,
        "flat_receipt",
        errors,
    )


def _verify_ed25519(pub_key: ed25519.Ed25519PublicKey, data: bytes, sig_b64: str) -> bool:
    try:
        sig_raw = _b64decode_strict(sig_b64)
        pub_key.verify(sig_raw, data)
        return True
    except (InvalidSignature, ValueError):
        return False


def _verify_merkle_and_seal(
    merkle_proof_data: dict[str, Any],
    epoch_seal_data: dict[str, Any],
    *,
    pub_key: ed25519.Ed25519PublicKey,
    pub_fingerprint: str,
    observed_clip_sha256: str | None,
    errors: list[str],
    details: dict[str, Any],
) -> tuple[bool, bool, bool]:
    """Independently verify block hash, Merkle inclusion against sealed root, and seal signature."""
    block_hash_valid = False
    merkle_inclusion_valid = False
    seal_signature_valid = False

    # 1. Validate epoch_seal.json fields & Ed25519 signature
    seal_merkle_root = epoch_seal_data.get("merkle_root")
    seal_sig_b64 = epoch_seal_data.get("signature_base64") or epoch_seal_data.get("signature_b64")
    seal_tenant_id = epoch_seal_data.get("tenant_id")
    seal_epoch_index = epoch_seal_data.get("epoch_index")
    seal_start_seq = epoch_seal_data.get("start_sequence")
    seal_end_seq = epoch_seal_data.get("end_sequence")
    seal_fp = epoch_seal_data.get("public_key_fingerprint")

    seal_fields_ok = (
        isinstance(seal_tenant_id, int)
        and not isinstance(seal_tenant_id, bool)
        and isinstance(seal_epoch_index, int)
        and not isinstance(seal_epoch_index, bool)
        and isinstance(seal_start_seq, int)
        and not isinstance(seal_start_seq, bool)
        and isinstance(seal_end_seq, int)
        and not isinstance(seal_end_seq, bool)
        and seal_start_seq >= 1
        and seal_end_seq >= seal_start_seq
        and _is_hex64(seal_merkle_root)
        and isinstance(seal_sig_b64, str)
    )
    if not seal_fields_ok:
        errors.append("Malformed or incomplete epoch_seal.json fields")
    else:
        assert isinstance(seal_merkle_root, str)
        assert isinstance(seal_sig_b64, str)
        details["seal_epoch_index"] = seal_epoch_index
        details["seal_range"] = [seal_start_seq, seal_end_seq]
        details["seal_merkle_root"] = seal_merkle_root

        fp_ok = True
        if isinstance(seal_fp, str) and seal_fp:
            if not hmac.compare_digest(seal_fp.lower(), pub_fingerprint.lower()):
                fp_ok = False
                errors.append(
                    f"epoch_seal.json public_key_fingerprint {seal_fp} does not match "
                    f"pinned public key fingerprint {pub_fingerprint}"
                )

        if fp_ok:
            preimage = MerkleAuditEngine.epoch_seal_preimage(
                tenant_id=seal_tenant_id,
                epoch_index=seal_epoch_index,
                start_sequence=seal_start_seq,
                end_sequence=seal_end_seq,
                merkle_root=seal_merkle_root,
            )
            seal_signature_valid = _verify_ed25519(pub_key, preimage, seal_sig_b64)
            if not seal_signature_valid:
                errors.append("epoch_seal.json Ed25519 signature verification failed")

    # 2. Recompute block hash from stored block header fields and payload_json
    block = merkle_proof_data.get("block")
    if not isinstance(block, dict):
        # Allow flat block header fields directly in merkle_proof.json if 'block' wrapper omitted
        block = merkle_proof_data

    seq_num = block.get("sequence_number")
    prev_hash = block.get("prev_hash")
    ts_iso = block.get("timestamp_iso") or block.get("created_at_iso") or block.get("created_at")
    tenant_id = block.get("tenant_id")
    actor_id = block.get("actor_id")
    action = block.get("action")
    payload_json = block.get("payload_json") if "payload_json" in block else block.get("payload")
    stored_block_hash = block.get("block_hash") or merkle_proof_data.get("block_hash")

    block_fields_ok = (
        isinstance(seq_num, int)
        and not isinstance(seq_num, bool)
        and seq_num >= 1
        and _is_hex64(prev_hash)
        and isinstance(ts_iso, str)
        and bool(ts_iso.strip())
        and isinstance(tenant_id, int)
        and not isinstance(tenant_id, bool)
        and (actor_id is None or (isinstance(actor_id, int) and not isinstance(actor_id, bool)))
        and isinstance(action, str)
        and bool(action)
        and isinstance(payload_json, dict)
    )
    recomputed_block_hash: str | None = None
    if not block_fields_ok:
        errors.append("Malformed or incomplete audit block fields in merkle_proof.json")
    else:
        assert isinstance(prev_hash, str)
        assert isinstance(ts_iso, str)
        assert isinstance(action, str)
        assert isinstance(payload_json, dict)
        recomputed_block_hash = compute_block_hash(
            sequence_number=seq_num,
            prev_hash=prev_hash,
            created_at_iso=ts_iso,
            tenant_id=tenant_id,
            actor_id=actor_id,
            action=action,
            payload_json=payload_json,
        )
        details["recomputed_block_hash"] = recomputed_block_hash
        details["block_sequence_number"] = seq_num

        hash_checks_ok = True
        if stored_block_hash is not None:
            if not isinstance(stored_block_hash, str) or not hmac.compare_digest(
                recomputed_block_hash, stored_block_hash.lower()
            ):
                hash_checks_ok = False
                errors.append(
                    f"Audit block hash mismatch: recomputed {recomputed_block_hash}, "
                    f"recorded {stored_block_hash}"
                )

        top_seq = merkle_proof_data.get("sequence_number")
        if top_seq is not None and top_seq != seq_num:
            hash_checks_ok = False
            errors.append(
                f"merkle_proof.json sequence_number {top_seq} diverges from block {seq_num}"
            )

        if seal_fields_ok:
            if tenant_id != seal_tenant_id:
                hash_checks_ok = False
                errors.append(
                    f"Audit block tenant_id {tenant_id} diverges from seal tenant_id {seal_tenant_id}"
                )
            if not (seal_start_seq <= seq_num <= seal_end_seq):
                hash_checks_ok = False
                errors.append(
                    f"Audit block sequence {seq_num} is outside sealed range "
                    f"[{seal_start_seq}, {seal_end_seq}]"
                )

        # If the audit block payload references a clip digest, bind it to the clip bytes!
        block_clip_sha = payload_json.get("clip_sha256") or payload_json.get("sha256")
        if isinstance(block_clip_sha, str) and observed_clip_sha256 is not None:
            details["clip_bound_in_block"] = True
            if not hmac.compare_digest(block_clip_sha.lower(), observed_clip_sha256.lower()):
                hash_checks_ok = False
                errors.append(
                    f"Audit block payload clip SHA-256 {block_clip_sha} does not match "
                    f"observed clip SHA-256 {observed_clip_sha256}"
                )
        else:
            details["clip_bound_in_block"] = False

        block_hash_valid = hash_checks_ok

    # 3. Verify Merkle inclusion proof of recomputed block hash against epoch_seal.merkle_root
    raw_proof = (
        merkle_proof_data.get("proof_path")
        if "proof_path" in merkle_proof_data
        else merkle_proof_data.get("proof")
    )
    proof_schema_ok = isinstance(raw_proof, list) and all(
        isinstance(step, dict)
        and step.get("position") in ("left", "right")
        and _is_hex64(step.get("hash"))
        for step in raw_proof
    )
    if not proof_schema_ok:
        errors.append("Malformed Merkle proof_path in merkle_proof.json")
    elif recomputed_block_hash is not None and _is_hex64(seal_merkle_root):
        assert isinstance(seal_merkle_root, str)
        proof_root = merkle_proof_data.get("merkle_root")
        root_consistent = True
        if proof_root is not None and (
            not isinstance(proof_root, str)
            or not hmac.compare_digest(proof_root.lower(), seal_merkle_root.lower())
        ):
            root_consistent = False
            errors.append(
                f"merkle_proof.json merkle_root {proof_root} does not match "
                f"epoch_seal.json merkle_root {seal_merkle_root}"
            )
        verified_proof = MerkleTree.verify_proof(
            recomputed_block_hash,
            raw_proof,
            seal_merkle_root,
        )
        merkle_inclusion_valid = root_consistent and verified_proof
        if not verified_proof:
            errors.append(
                "Merkle inclusion proof failed for recomputed block hash against sealed root"
            )

    return block_hash_valid, merkle_inclusion_valid, seal_signature_valid


def verify_evidence_bundle(
    bundle_path: str | Path,
    *,
    public_key_pem: bytes | str | None = None,
    rot: Any | None = None,
    allow_self_signed_bundle: bool = False,
) -> EvidenceVerificationReport:
    """Independently verify a packaged Sentinel evidence bundle (.zip or directory).

    Never queries a database and never trusts any ``valid`` or ``verified``
    boolean stored inside bundle metadata. Fails closed unless a pinned
    ``public_key_pem`` or enrolled KeyVault (``rot``) is provided, or
    ``allow_self_signed_bundle=True`` is explicitly passed.
    """
    path = Path(bundle_path)
    errors: list[str] = []
    details: dict[str, Any] = {"bundle_path": str(path)}

    try:
        reader_cm = _BundleReader(path)
        reader = reader_cm.__enter__()
    except Exception as exc:
        return EvidenceVerificationReport(
            valid=False,
            clip_sha256_valid=False,
            receipt_signature_valid=False,
            block_hash_valid=None,
            merkle_inclusion_valid=None,
            seal_signature_valid=None,
            errors=[str(exc)],
            details=details,
        )

    try:
        details["members"] = reader.list_members()

        # 1. Resolve Ed25519 public key (fail closed without pinned key or enrolled KeyVault)
        resolved_pem: bytes | str | None = public_key_pem
        if resolved_pem is not None:
            details["key_source"] = "pinned"
        elif reader.has("public_key.pem") and (rot is not None or allow_self_signed_bundle):
            resolved_pem = reader.read_bytes("public_key.pem", max_bytes=65536)
            details["key_source"] = "rot_enrolled" if rot is not None else "bundle"
        elif reader.has("public_key.pem"):
            details["key_source"] = "untrusted_bundle"
        else:
            details["key_source"] = "missing"

        pub_key: ed25519.Ed25519PublicKey | None = None
        pub_fingerprint: str | None = None
        if resolved_pem is None:
            if details["key_source"] == "untrusted_bundle":
                errors.append(
                    "No pinned public_key_pem or enrolled KeyVault (rot) supplied; "
                    "refusing untrusted self-signed bundle key"
                )
            else:
                errors.append(
                    "No Ed25519 public key provided (--pubkey) and bundle lacks public_key.pem"
                )
        else:
            try:
                pub_key, pub_fingerprint = _load_ed25519_public_key(resolved_pem)
                details["public_key_fingerprint"] = pub_fingerprint
                if rot is not None and public_key_pem is None:
                    pem_str = (
                        resolved_pem.decode("utf-8")
                        if isinstance(resolved_pem, (bytes, bytearray))
                        else str(resolved_pem)
                    )
                    if not rot.vault.is_enrolled_public_key_pem(
                        pem_str,
                        expected_fingerprint=pub_fingerprint,
                    ):
                        errors.append(
                            "Bundled public_key.pem is not enrolled in appliance KeyVault ledger"
                        )
                        pub_key = None
            except Exception as exc:
                errors.append(f"Invalid Ed25519 public key PEM: {exc}")

        # 2. Load receipt.json
        if not reader.has("receipt.json"):
            errors.append("Missing required receipt.json in evidence bundle")
            return EvidenceVerificationReport(
                valid=False,
                clip_sha256_valid=False,
                receipt_signature_valid=False,
                block_hash_valid=None,
                merkle_inclusion_valid=None,
                seal_signature_valid=None,
                errors=errors,
                details=details,
            )

        try:
            receipt = json.loads(reader.read_bytes("receipt.json").decode("utf-8"))
            if not isinstance(receipt, dict):
                raise ValueError("receipt.json must contain a JSON object")
        except Exception as exc:
            errors.append(f"Failed to parse receipt.json: {exc}")
            return EvidenceVerificationReport(
                valid=False,
                clip_sha256_valid=False,
                receipt_signature_valid=False,
                block_hash_valid=None,
                merkle_inclusion_valid=None,
                seal_signature_valid=None,
                errors=errors,
                details=details,
            )

        (
            expected_clip_sha256,
            signed_receipt_bytes,
            receipt_sig_b64,
            receipt_fp,
            receipt_format,
            receipt_parse_errors,
        ) = _extract_receipt_digest_and_signing_material(receipt)
        details["receipt_format"] = receipt_format
        errors.extend(receipt_parse_errors)

        # 3. Recompute SHA-256 of clip bytes and verify against receipt.json
        clip_sha256_valid = False
        observed_clip_sha256: str | None = None
        clip_member, clip_err = _find_clip_member(reader, receipt)
        if clip_err is not None or clip_member is None:
            errors.append(clip_err or "Missing clip file in evidence bundle")
        else:
            details["clip_member"] = clip_member
            observed_clip_sha256, clip_size = reader.sha256_member(clip_member)
            details["observed_clip_sha256"] = observed_clip_sha256
            details["clip_size_bytes"] = clip_size
            details["expected_clip_sha256"] = expected_clip_sha256
            if not _is_hex64(expected_clip_sha256):
                errors.append("receipt.json missing valid 64-hex clip_sha256/sha256")
            else:
                assert isinstance(expected_clip_sha256, str)
                clip_sha256_valid = (
                    not receipt_parse_errors
                    and hmac.compare_digest(observed_clip_sha256.lower(), expected_clip_sha256.lower())
                )
                if not hmac.compare_digest(observed_clip_sha256.lower(), expected_clip_sha256.lower()):
                    errors.append(
                        f"Clip SHA-256 mismatch: expected {expected_clip_sha256}, "
                        f"computed {observed_clip_sha256}"
                    )

        # 4. Independently verify Ed25519 signature on receipt.json
        receipt_signature_valid = False
        if pub_key is not None and pub_fingerprint is not None:
            fp_match = True
            if receipt_fp is not None and not hmac.compare_digest(
                receipt_fp.lower(), pub_fingerprint.lower()
            ):
                fp_match = False
                errors.append(
                    f"receipt.json public_key_fingerprint {receipt_fp} does not match "
                    f"pinned public key fingerprint {pub_fingerprint}"
                )
            if not isinstance(receipt_sig_b64, str) or signed_receipt_bytes is None:
                errors.append("receipt.json missing Ed25519 signature")
            elif fp_match and not receipt_parse_errors:
                receipt_signature_valid = _verify_ed25519(
                    pub_key, signed_receipt_bytes, receipt_sig_b64
                )
                if not receipt_signature_valid:
                    errors.append("receipt.json Ed25519 signature verification failed")

        # 5. Optional Merkle proof + signed Epoch Seal verification
        has_proof = reader.has("merkle_proof.json")
        has_seal = reader.has("epoch_seal.json")
        block_hash_valid: bool | None = None
        merkle_inclusion_valid: bool | None = None
        seal_signature_valid: bool | None = None

        if has_proof or has_seal:
            if not (has_proof and has_seal):
                missing_name = "epoch_seal.json" if has_proof else "merkle_proof.json"
                errors.append(
                    f"Incomplete Merkle bundle: {missing_name} is missing"
                )
                block_hash_valid = False
                merkle_inclusion_valid = False
                seal_signature_valid = False
            elif pub_key is None or pub_fingerprint is None:
                block_hash_valid = False
                merkle_inclusion_valid = False
                seal_signature_valid = False
            else:
                try:
                    merkle_proof_data = json.loads(
                        reader.read_bytes("merkle_proof.json").decode("utf-8")
                    )
                    epoch_seal_data = json.loads(
                        reader.read_bytes("epoch_seal.json").decode("utf-8")
                    )
                    if not isinstance(merkle_proof_data, dict) or not isinstance(
                        epoch_seal_data, dict
                    ):
                        raise ValueError("merkle_proof.json and epoch_seal.json must be JSON objects")
                except Exception as exc:
                    errors.append(f"Failed to parse Merkle proof/seal JSON: {exc}")
                    block_hash_valid = False
                    merkle_inclusion_valid = False
                    seal_signature_valid = False
                else:
                    (
                        block_hash_valid,
                        merkle_inclusion_valid,
                        seal_signature_valid,
                    ) = _verify_merkle_and_seal(
                        merkle_proof_data,
                        epoch_seal_data,
                        pub_key=pub_key,
                        pub_fingerprint=pub_fingerprint,
                        observed_clip_sha256=observed_clip_sha256,
                        errors=errors,
                        details=details,
                    )

        if has_proof or has_seal:
            overall_valid = (
                clip_sha256_valid
                and receipt_signature_valid
                and bool(block_hash_valid)
                and bool(merkle_inclusion_valid)
                and bool(seal_signature_valid)
                and not errors
            )
        else:
            overall_valid = clip_sha256_valid and receipt_signature_valid and not errors

        return EvidenceVerificationReport(
            valid=overall_valid,
            clip_sha256_valid=clip_sha256_valid,
            receipt_signature_valid=receipt_signature_valid,
            block_hash_valid=block_hash_valid,
            merkle_inclusion_valid=merkle_inclusion_valid,
            seal_signature_valid=seal_signature_valid,
            errors=errors,
            details=details,
        )
    finally:
        reader_cm.__exit__(None, None, None)


def _serialize_receipt_obj(receipt: Any, clip_filename: str) -> dict[str, Any]:
    if isinstance(receipt, dict):
        out = dict(receipt)
        out.setdefault("clip_filename", clip_filename)
        return out
    return {
        "clip_filename": clip_filename,
        "tenant_id": receipt.tenant_id,
        "camera_id": receipt.camera_id,
        "alert_id": receipt.alert_id,
        "source_event_id": receipt.source_event_id,
        "clip_sha256": receipt.clip_sha256,
        "gop_count": receipt.gop_count,
        "gop_merkle_root": receipt.gop_merkle_root,
        "sei_chain_head": receipt.sei_chain_head,
        "epoch_id": receipt.epoch_id,
        "public_key_fingerprint": receipt.public_key_fingerprint,
        "signature_b64": receipt.signature_b64,
        "canonical_payload": dict(receipt.canonical_payload),
    }


def _serialize_audit_block_obj(block: Any) -> dict[str, Any]:
    if isinstance(block, dict):
        return dict(block)
    ts_iso = getattr(block, "timestamp_iso", None) or block.created_at.isoformat()
    return {
        "sequence_number": block.sequence_number,
        "prev_hash": block.prev_hash,
        "block_hash": block.block_hash,
        "tenant_id": block.tenant_id,
        "actor_id": block.actor_id,
        "action": block.action,
        "payload_json": dict(block.payload_json),
        "timestamp_iso": ts_iso,
    }


def _serialize_epoch_seal_obj(seal: Any) -> dict[str, Any]:
    if isinstance(seal, dict):
        return dict(seal)
    return {
        "tenant_id": seal.tenant_id,
        "epoch_index": seal.epoch_index,
        "start_sequence": seal.start_sequence,
        "end_sequence": seal.end_sequence,
        "merkle_root": seal.merkle_root,
        "signature_base64": seal.signature_base64,
        "public_key_fingerprint": seal.public_key_fingerprint,
        "sealed_at": seal.sealed_at.isoformat() if seal.sealed_at is not None else None,
    }


def package_evidence_bundle(
    output_path: str | Path,
    *,
    clip_path: str | Path | None = None,
    clip_bytes: bytes | None = None,
    clip_filename: str | None = None,
    receipt: dict[str, Any] | Any,
    public_key_pem: bytes | str | None = None,
    merkle_proof: dict[str, Any] | None = None,
    epoch_seal: dict[str, Any] | Any | None = None,
    audit_block: dict[str, Any] | Any | None = None,
) -> Path:
    """Package clip + receipt (+ optional Merkle proof, epoch seal, pubkey) into a reproducible ``.zip``."""
    if clip_bytes is None and clip_path is None:
        raise ValueError("Either clip_path or clip_bytes must be provided")
    if clip_bytes is not None and clip_path is not None:
        raise ValueError("Provide only one of clip_path or clip_bytes")

    if clip_path is not None:
        resolved_clip_path = Path(clip_path)
        raw_clip = resolved_clip_path.read_bytes()
        resolved_clip_name = clip_filename or resolved_clip_path.name
    else:
        assert clip_bytes is not None
        raw_clip = bytes(clip_bytes)
        resolved_clip_name = clip_filename or "clip.mp4"

    resolved_clip_name = Path(resolved_clip_name).name
    if resolved_clip_name in _METADATA_FILENAMES:
        raise ValueError(f"clip_filename cannot collide with reserved metadata file {resolved_clip_name!r}")

    entries: dict[str, bytes] = {
        resolved_clip_name: raw_clip,
        "receipt.json": (
            json.dumps(_serialize_receipt_obj(receipt, resolved_clip_name), sort_keys=True, indent=2)
            + "\n"
        ).encode("utf-8"),
    }

    if public_key_pem is not None:
        pem_bytes = (
            public_key_pem.encode("utf-8")
            if isinstance(public_key_pem, str)
            else bytes(public_key_pem)
        )
        entries["public_key.pem"] = pem_bytes

    if merkle_proof is not None:
        proof_obj = dict(merkle_proof)
        if audit_block is not None:
            proof_obj["block"] = _serialize_audit_block_obj(audit_block)
        entries["merkle_proof.json"] = (
            json.dumps(proof_obj, sort_keys=True, indent=2) + "\n"
        ).encode("utf-8")

    if epoch_seal is not None:
        entries["epoch_seal.json"] = (
            json.dumps(_serialize_epoch_seal_obj(epoch_seal), sort_keys=True, indent=2) + "\n"
        ).encode("utf-8")

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(entries.keys()):
            info = zipfile.ZipInfo(filename=name, date_time=_REPRODUCIBLE_ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, entries[name])
    return out
