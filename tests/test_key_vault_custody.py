"""Tests for Rank 37 — KeyVault / hardware-backed key custody (F-13).

Covers:
1. External wrap-key secret separation proof (sentinel-data + machine-id alone cannot unseal).
2. Co-located wrap-key detection (warning in non-prod, hard refusal in production) & KMS callback.
3. Live atomic wrap-key rotation (``rewrap_sealed_state``) across providers & epochs + recovery checks.
4. Deterministic mocked ``TPM2WrapProvider`` PCR (0, 7) sealing, unsealing, and PCR-7 mutation refusal.
5. Honest status telemetry, legacy v1 sealed-state backward compatibility, and ``VAULT_HOST_BOUND_ONLY``
   production startup validation warning.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import shutil
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import pytest

from sentinel.config import SentinelConfig
from sentinel.provenance.key_vault import (
    MASTER_SALT_FILENAME,
    SEALED_STATE_FILENAME,
    VAULT_WRAP_INFO,
    ExternalSecretWrapProvider,
    HostBoundSoftwareWrapProvider,
    KeyVault,
    KeyVaultError,
    TPM2WrapProvider,
    _hkdf_sha256,
    _read_machine_binding,
)
from sentinel.security.hardware_rot import HardwareRootOfTrust
from sentinel.startup_validation import validate_startup_config


@dataclass
class SimulatedTPM2Backend:
    """Deterministic TPM 2.0 ESAPI simulator enforcing SHA-256 PCR policy sealing."""

    pcrs: dict[int, bytes] = field(
        default_factory=lambda: {
            0: hashlib.sha256(b"uefi-firmware-measurement-v1").digest(),
            7: hashlib.sha256(b"secure-boot-db-policy-v1").digest(),
        }
    )
    srk_secret: bytes = field(default_factory=lambda: secrets.token_bytes(32))
    seal_calls: int = 0
    unseal_calls: int = 0

    def extend_pcr(self, pcr_index: int, measurement: bytes) -> bytes:
        current = self.pcrs.get(pcr_index, b"\x00" * 32)
        updated = hashlib.sha256(current + measurement).digest()
        self.pcrs[pcr_index] = updated
        return updated

    def _policy_digest(self, pcr_indices: tuple[int, ...]) -> bytes:
        h = hashlib.sha256()
        for idx in sorted(pcr_indices):
            h.update(f"pcr:{idx}:".encode("ascii"))
            h.update(self.pcrs.get(idx, b"\x00" * 32))
        return h.digest()

    def seal(
        self,
        secret: bytes,
        *,
        pcr_indices: tuple[int, ...] = (0, 7),
        aad: bytes = b"",
    ) -> dict[str, Any]:
        self.seal_calls += 1
        policy_digest = self._policy_digest(pcr_indices)
        seal_key = hashlib.sha256(self.srk_secret + policy_digest).digest()
        nonce = secrets.token_bytes(12)
        ct = AESGCM(seal_key).encrypt(nonce, secret, policy_digest + aad)
        return {
            "pcr_bank": "sha256",
            "pcr_indices": list(pcr_indices),
            "policy_digest_hex": policy_digest.hex(),
            "nonce_b64": base64.b64encode(nonce).decode("ascii"),
            "private_b64": base64.b64encode(ct).decode("ascii"),
        }

    def unseal(
        self,
        blob: dict[str, Any],
        *,
        pcr_indices: tuple[int, ...] = (0, 7),
        aad: bytes = b"",
    ) -> bytes:
        self.unseal_calls += 1
        expected_policy = bytes.fromhex(blob["policy_digest_hex"])
        current_policy = self._policy_digest(pcr_indices)
        if not hmac.compare_digest(current_policy, expected_policy):
            raise RuntimeError(
                f"TPM2_RC_POLICY_FAIL: PCR {pcr_indices} digest mismatch "
                f"(sealed={expected_policy.hex()[:16]} current={current_policy.hex()[:16]})"
            )
        seal_key = hashlib.sha256(self.srk_secret + current_policy).digest()
        nonce = base64.b64decode(blob["nonce_b64"])
        ct = base64.b64decode(blob["private_b64"])
        return AESGCM(seal_key).decrypt(nonce, ct, current_policy + aad)


def _valid_prod_config(tmp_path: Path) -> SentinelConfig:
    secret_dir = tmp_path / "sentinel-data" / "secrets"
    secret_dir.mkdir(parents=True, exist_ok=True)
    redis_pw = tmp_path / "redis.pw"
    redis_pw.write_text("Tr0ng-R3dis-Secret-2026!\n", encoding="utf-8")
    db_pw = tmp_path / "postgres.pw"
    db_pw.write_text("Tr0ng-Pg-Secret-2026!\n", encoding="utf-8")
    return SentinelConfig(
        environment="production",
        debug=False,
        server={"debug": False},
        security={"secret_dir": str(secret_dir)},
        redis={"url": "redis://redis:6379/0", "password_file": str(redis_pw)},
        database={
            "url": "postgresql+asyncpg://sentinel@postgres:5432/sentinel",
            "password_file": str(db_pw),
        },
        storage={
            "models_dir": str(tmp_path / "models"),
            "clips_dir": str(tmp_path / "clips"),
            "retention_days": 30,
        },
    )


def _write_external_key_file(path: Path, raw_key: bytes | None = None) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    key_bytes = raw_key if raw_key is not None else secrets.token_bytes(32)
    path.write_bytes(key_bytes)
    return key_bytes


# ---------------------------------------------------------------------------
# 1. Secret Separation Proof (F-13)
# ---------------------------------------------------------------------------


def test_external_secret_separation_blocks_host_only_and_wrong_key_unseal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SENTINEL_VAULT_WRAP_KEY_FILE", raising=False)
    monkeypatch.delenv("SENTINEL_VAULT_WRAP_KEY", raising=False)
    monkeypatch.setenv("SENTINEL_VAULT_MACHINE_ID", "appliance-machine-id-fixed-001")

    vault_dir = tmp_path / "sentinel-data" / "secrets" / "key_vault"
    ext_key_file = tmp_path / "run_secrets" / "vault_wrap_key"
    wrong_key_file = tmp_path / "run_secrets" / "wrong_wrap_key"
    _write_external_key_file(ext_key_file)
    _write_external_key_file(wrong_key_file)

    ext_provider = ExternalSecretWrapProvider(key_file=ext_key_file, vault_dir=vault_dir)
    vault = KeyVault(key_dir=vault_dir, wrap_provider=ext_provider)

    # Check honest status and persisted sealed envelope metadata
    st = vault.status()
    assert st["backend_type"] == "external_secret_kek"
    assert st["custody_assurance"] == "external_secret_kms"
    assert st["tpm_sealed_active"] is False
    assert st["wrap_key_separated"] is True

    sealed_json = json.loads((vault_dir / SEALED_STATE_FILENAME).read_text(encoding="utf-8"))
    assert sealed_json["wrap_backend"] == "external_secret_kek"
    assert sealed_json["custody_assurance"] == "external_secret_kms"
    assert sealed_json["wrap_key_separated"] is True

    # Sign payload in Epoch 0, rotate to Epoch 1, sign payload in Epoch 1
    payload_e0 = b"evidence-manifest-epoch-0"
    e0, sig_e0, _ = vault.sign_with_epoch(payload_e0)
    assert e0 == 0
    vault.rotate_epoch()
    payload_e1 = b"evidence-manifest-epoch-1"
    e1, sig_e1, _ = vault.sign_with_epoch(payload_e1)
    assert e1 == 1
    vault.close()

    # Copy ENTIRE vault_dir (as an attacker or backup restore would) to a new directory
    restored_dir = tmp_path / "restored_vault"
    shutil.copytree(vault_dir, restored_dir)

    # 1. Full vault_dir + same /etc/machine-id via HostBoundSoftwareWrapProvider MUST FAIL!
    with pytest.raises(KeyVaultError) as host_exc:
        KeyVault(key_dir=restored_dir, wrap_provider=HostBoundSoftwareWrapProvider())
    assert isinstance(host_exc.value.__cause__, InvalidTag)

    with pytest.raises(KeyVaultError):
        KeyVault.verify_recovery(restored_dir, HostBoundSoftwareWrapProvider())

    # 2. Wrong external wrap key MUST FAIL!
    wrong_provider = ExternalSecretWrapProvider(key_file=wrong_key_file)
    with pytest.raises(KeyVaultError) as wrong_exc:
        KeyVault(key_dir=restored_dir, wrap_provider=wrong_provider)
    assert isinstance(wrong_exc.value.__cause__, InvalidTag)

    # 3. Correct ExternalSecretWrapProvider unseals cleanly across reboot/restore and verifies Epoch 0 & 1!
    correct_provider = ExternalSecretWrapProvider(key_file=ext_key_file)
    restored_vault = KeyVault(key_dir=restored_dir, wrap_provider=correct_provider)
    assert restored_vault.current_epoch_id == 1
    assert restored_vault.verify_bytes(payload_e0, sig_e0, epoch_id=0) is True
    assert restored_vault.verify_bytes(payload_e1, sig_e1, epoch_id=1) is True
    restored_vault.close()

    # 4. verify_recovery helper proves restored backup + external KEK + historical signatures!
    recovery_report = KeyVault.verify_recovery(
        restored_dir,
        ExternalSecretWrapProvider(key_file=ext_key_file),
        sample_signatures=[(0, payload_e0, sig_e0), (1, payload_e1, sig_e1)],
    )
    assert recovery_report["ok"] is True
    assert recovery_report["current_epoch_id"] == 1
    assert recovery_report["epochs_verified"] == [0, 1]
    assert recovery_report["sample_signatures_verified"] == 2
    assert recovery_report["custody_assurance"] == "external_secret_kms"
    assert recovery_report["wrap_key_separated"] is True


def test_external_secret_colocation_entropy_kms_and_env_autoselection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SENTINEL_VAULT_WRAP_KEY_FILE", raising=False)
    monkeypatch.delenv("SENTINEL_VAULT_WRAP_KEY", raising=False)

    vault_dir = tmp_path / "sentinel-data" / "secrets" / "key_vault"

    # Reject short (<32B), empty, and missing key files
    short_file = tmp_path / "short.key"
    short_file.write_bytes(b"too-short-secret")
    with pytest.raises(KeyVaultError, match="at least 32 bytes"):
        ExternalSecretWrapProvider(key_file=short_file)

    empty_file = tmp_path / "empty.key"
    empty_file.write_bytes(b"   \n")
    with pytest.raises(KeyVaultError, match="empty"):
        ExternalSecretWrapProvider(key_file=empty_file)

    with pytest.raises(KeyVaultError, match="does not exist"):
        ExternalSecretWrapProvider(key_file=tmp_path / "missing.key")

    # Co-located key file inside sentinel-data -> refused in production, warned in non-prod
    colocated_key = tmp_path / "sentinel-data" / "colocated_wrap.key"
    _write_external_key_file(colocated_key)

    with pytest.raises(KeyVaultError, match="co-located"):
        ExternalSecretWrapProvider(
            key_file=colocated_key, vault_dir=vault_dir, environment="production"
        )

    dev_colocated = ExternalSecretWrapProvider(
        key_file=colocated_key, vault_dir=vault_dir, environment="test"
    )
    assert dev_colocated.colocated_warning is True
    assert dev_colocated.wrap_key_separated is False

    # Env auto-selection via SENTINEL_VAULT_WRAP_KEY_FILE
    separated_key = tmp_path / "external_secrets" / "vault_wrap.key"
    _write_external_key_file(separated_key)
    monkeypatch.setenv("SENTINEL_VAULT_WRAP_KEY_FILE", str(separated_key))
    auto_vault = KeyVault(key_dir=vault_dir)
    assert auto_vault.backend_type == "external_secret_kek"
    assert auto_vault.custody_assurance == "external_secret_kms"
    assert auto_vault.wrap_key_separated is True
    auto_vault.close()
    monkeypatch.delenv("SENTINEL_VAULT_WRAP_KEY_FILE", raising=False)

    # KMS callback + portable recovery across changed machine-id when bind_machine_id=False
    kms_master = secrets.token_bytes(32)
    kms_calls: list[bytes] = []

    def _kms_unwrap(ctx: bytes) -> bytes:
        kms_calls.append(ctx)
        return kms_master

    kms_vault_dir = tmp_path / "kms_vault"
    monkeypatch.setenv("SENTINEL_VAULT_MACHINE_ID", "host-A-original")
    kms_provider = ExternalSecretWrapProvider(
        kms_unwrap_fn=_kms_unwrap, bind_machine_id=False
    )
    v_kms = KeyVault(key_dir=kms_vault_dir, wrap_provider=kms_provider)
    msg = b"kms-portable-record"
    sig = v_kms.sign_bytes(msg)
    v_kms.close()

    # Simulate disaster recovery onto a brand-new host with a different machine-id
    monkeypatch.setenv("SENTINEL_VAULT_MACHINE_ID", "host-B-replacement")
    v_kms_restored = KeyVault(
        key_dir=kms_vault_dir,
        wrap_provider=ExternalSecretWrapProvider(
            kms_unwrap_fn=_kms_unwrap, bind_machine_id=False
        ),
    )
    assert v_kms_restored.verify_bytes(msg, sig, epoch_id=0) is True
    assert len(kms_calls) >= 2
    v_kms_restored.close()


# ---------------------------------------------------------------------------
# 2. Live Wrap-Key Rotation & Epoch Continuity
# ---------------------------------------------------------------------------


def test_live_rewrap_rotation_preserves_all_epochs_and_invalidates_old_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SENTINEL_VAULT_WRAP_KEY_FILE", raising=False)
    monkeypatch.delenv("SENTINEL_VAULT_WRAP_KEY", raising=False)
    monkeypatch.setenv("SENTINEL_VAULT_MACHINE_ID", "rotation-host-id-42")

    vault_dir = tmp_path / "rot_vault"
    key1_file = tmp_path / "secrets_ext" / "kek_v1.key"
    key2_file = tmp_path / "secrets_ext" / "kek_v2.key"
    key1_bytes = _write_external_key_file(key1_file)
    _write_external_key_file(key2_file)

    # Start in HostBoundSoftwareWrapProvider -> Epoch 0 & Epoch 1
    vault = KeyVault(key_dir=vault_dir, wrap_provider=HostBoundSoftwareWrapProvider())
    assert vault.custody_assurance == "host_bound_only"

    msg_e0 = b"payload-epoch-0-host-bound"
    e0, sig_e0, _ = vault.sign_with_epoch(msg_e0)
    assert e0 == 0

    vault.rotate_epoch()
    msg_e1 = b"payload-epoch-1-host-bound"
    e1, sig_e1, _ = vault.sign_with_epoch(msg_e1)
    assert e1 == 1

    # Rewrap 1: HostBoundSoftwareWrapProvider -> ExternalSecretWrapProvider(key1 in-memory to test zeroization)
    prov1 = ExternalSecretWrapProvider(secret_bytes=key1_bytes)
    assert prov1._secret_buf is not None
    prov1_buf_ref = prov1._secret_buf
    rewrap1 = vault.rewrap_sealed_state(prov1)
    assert rewrap1["ok"] is True
    assert rewrap1["previous_backend"] == "host_bound_software_ratchet"
    assert rewrap1["new_backend"] == "external_secret_kek"
    assert rewrap1["new_custody_assurance"] == "external_secret_kms"
    assert rewrap1["roundtrip_verified"] is True
    assert rewrap1["epochs_preserved"] == 2

    vault.rotate_epoch()
    msg_e2 = b"payload-epoch-2-ext-key1"
    e2, sig_e2, _ = vault.sign_with_epoch(msg_e2)
    assert e2 == 2

    # Rewrap 2: ExternalSecretWrapProvider(key1) -> ExternalSecretWrapProvider(key2)
    prov2 = ExternalSecretWrapProvider(key_file=key2_file)
    rewrap2 = vault.rewrap_sealed_state(prov2)
    assert rewrap2["ok"] is True
    assert rewrap2["previous_backend"] == "external_secret_kek"
    assert rewrap2["new_backend"] == "external_secret_kek"
    assert rewrap2["roundtrip_verified"] is True
    assert rewrap2["epochs_preserved"] == 3

    # Old in-memory provider key material was zeroized during rewrap!
    assert bytes(prov1_buf_ref) == b"\x00" * len(prov1_buf_ref)

    vault.rotate_epoch()
    msg_e3 = b"payload-epoch-3-ext-key2"
    e3, sig_e3, _ = vault.sign_with_epoch(msg_e3)
    assert e3 == 3
    vault.close()

    # Simulate full process restart:
    # - Host-bound provider can NO LONGER unseal
    with pytest.raises(KeyVaultError):
        KeyVault(key_dir=vault_dir, wrap_provider=HostBoundSoftwareWrapProvider())

    # - Old external key1 can NO LONGER unseal
    with pytest.raises(KeyVaultError):
        KeyVault(key_dir=vault_dir, wrap_provider=ExternalSecretWrapProvider(key_file=key1_file))

    # - New external key2 unseals cleanly and verifies ALL 4 historical epochs!
    restarted = KeyVault(
        key_dir=vault_dir, wrap_provider=ExternalSecretWrapProvider(key_file=key2_file)
    )
    assert restarted.current_epoch_id == 3
    assert len(restarted.list_epochs()) == 4
    assert restarted.verify_bytes(msg_e0, sig_e0, epoch_id=0) is True
    assert restarted.verify_bytes(msg_e1, sig_e1, epoch_id=1) is True
    assert restarted.verify_bytes(msg_e2, sig_e2, epoch_id=2) is True
    assert restarted.verify_bytes(msg_e3, sig_e3, epoch_id=3) is True
    restarted.close()


# ---------------------------------------------------------------------------
# 3. Mocked TPM2WrapProvider with PCR (0, 7) Seal/Unseal & PCR 7 Refusal
# ---------------------------------------------------------------------------


def test_tpm2_wrap_provider_pcr_seal_unseal_and_pcr7_mutation_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SENTINEL_VAULT_WRAP_KEY_FILE", raising=False)
    monkeypatch.delenv("SENTINEL_VAULT_WRAP_KEY", raising=False)

    sim_tpm = SimulatedTPM2Backend()
    tpm_provider = TPM2WrapProvider(pcr_indices=(0, 7), tpm_backend=sim_tpm)
    # Honest before any ESAPI seal/unseal has succeeded
    assert tpm_provider.tpm_sealed_active is False

    vault_dir = tmp_path / "tpm_vault"
    rot = HardwareRootOfTrust(key_dir=vault_dir, wrap_provider=tpm_provider)

    # After real/injected TPM ESAPI seal/unseal round-trip succeeded -> active & hardware_tpm2
    kv_status = rot.vault.status()
    rot_status = rot.status()
    assert kv_status["tpm_sealed_active"] is True
    assert kv_status["custody_assurance"] == "hardware_tpm2"
    assert kv_status["backend_type"] == "tpm2_pcr_sealed"
    assert kv_status["wrap_key_separated"] is True
    assert rot_status["tpm_sealed_active"] is True
    assert rot_status["custody_assurance"] == "hardware_tpm2"
    assert rot_status["backend_type"] == "tpm2_pcr_sealed"
    assert rot_status["wrap_key_separated"] is True
    assert sim_tpm.seal_calls >= 1
    assert sim_tpm.unseal_calls >= 1

    sealed_doc = json.loads((vault_dir / SEALED_STATE_FILENAME).read_text(encoding="utf-8"))
    assert sealed_doc["wrap_backend"] == "tpm2_pcr_sealed"
    assert sealed_doc["custody_assurance"] == "hardware_tpm2"
    assert sealed_doc["pcr_indices"] == [0, 7]

    payload = b"tpm2-sealed-evidence-frame"
    sig = rot.sign_bytes(payload)
    rot.vault.close()

    # Reboot with intact PCRs (0, 7) -> unseals cleanly
    reopened = KeyVault(
        key_dir=vault_dir,
        wrap_provider=TPM2WrapProvider(pcr_indices=(0, 7), tpm_backend=sim_tpm),
    )
    assert reopened.tpm_sealed_active is True
    assert reopened.verify_bytes(payload, sig, epoch_id=0) is True
    reopened.close()

    # Mutate PCR 7 (e.g., Secure Boot / firmware tampering) -> unseal MUST refuse with KeyVaultError!
    sim_tpm.extend_pcr(7, b"unauthorized-boot-shim-change")
    tampered_provider = TPM2WrapProvider(pcr_indices=(0, 7), tpm_backend=sim_tpm)
    with pytest.raises(KeyVaultError, match="unseal refused"):
        KeyVault(key_dir=vault_dir, wrap_provider=tampered_provider)
    assert tampered_provider.tpm_sealed_active is False

    # Absent TPM ESAPI backend must NEVER claim tpm_sealed_active=True
    with monkeypatch.context() as mp:
        mp.setattr("sentinel.provenance.key_vault._detect_pytss_backend", lambda _dev=None: None)
        unavailable_tpm = TPM2WrapProvider()
        assert unavailable_tpm.is_available is False
        assert unavailable_tpm.tpm_sealed_active is False
        assert unavailable_tpm.status()["tpm_sealed_active"] is False
        with pytest.raises(KeyVaultError, match="unavailable"):
            KeyVault(key_dir=tmp_path / "no_tpm_vault", wrap_provider=unavailable_tpm)


# ---------------------------------------------------------------------------
# 4. Honest Host-Bound Status, Legacy v1 Compat & Production Startup Warning
# ---------------------------------------------------------------------------


def test_host_bound_honest_status_legacy_v1_compat_and_prod_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SENTINEL_VAULT_WRAP_KEY_FILE", raising=False)
    monkeypatch.delenv("SENTINEL_VAULT_WRAP_KEY", raising=False)
    monkeypatch.delenv("SENTINEL_ENV", raising=False)
    monkeypatch.delenv("SENTINEL_ENVIRONMENT", raising=False)
    monkeypatch.setattr("sentinel.provenance.key_vault.probe_tpm2_capability", lambda: (False, False))

    # 1. HostBoundSoftwareWrapProvider reports honest status on KeyVault & HardwareRootOfTrust
    vault_dir = tmp_path / "host_only_vault"
    rot = HardwareRootOfTrust(key_dir=vault_dir)
    kv_st = rot.vault.status()
    rot_st = rot.status()
    for st in (kv_st, rot_st):
        assert st["custody_assurance"] == "host_bound_only"
        assert st["backend_type"] == "host_bound_software_ratchet"
        assert st["tpm_sealed_active"] is False
        assert st["wrap_key_separated"] is False

    # 2. Backward compatibility with pre-Rank-37 schema_version=1 ("software_forward_ratchet") vault
    legacy_v1_dir = tmp_path / "legacy_v1_vault"
    legacy_v1_dir.mkdir(parents=True)
    monkeypatch.setenv("SENTINEL_VAULT_MACHINE_ID", "legacy-host-machine-007")
    salt = secrets.token_bytes(32)
    (legacy_v1_dir / MASTER_SALT_FILENAME).write_bytes(salt)
    vault_id = hashlib.sha256(salt).hexdigest()[:16]
    wrap_key = _hkdf_sha256(_read_machine_binding(), salt, VAULT_WRAP_INFO, 32)
    raw_seed = secrets.token_bytes(32)
    mac_root = secrets.token_bytes(32)
    nonce = secrets.token_bytes(12)
    aad = f"sentinel-key-vault-v1|{vault_id}|epoch:0".encode("ascii")
    ct = AESGCM(wrap_key).encrypt(nonce, raw_seed + mac_root, aad)
    v1_envelope = {
        "schema_version": 1,
        "vault_id": vault_id,
        "backend_type": "software_forward_ratchet",
        "epoch_id": 0,
        "nonce_b64": base64.b64encode(nonce).decode("ascii"),
        "ciphertext_b64": base64.b64encode(ct).decode("ascii"),
        "sealed_at": "2026-01-01T00:00:00+00:00",
    }
    (legacy_v1_dir / SEALED_STATE_FILENAME).write_text(json.dumps(v1_envelope), encoding="utf-8")

    loaded_v1 = KeyVault(key_dir=legacy_v1_dir)
    assert loaded_v1.vault_id == vault_id
    assert loaded_v1.current_epoch_id == 0
    assert loaded_v1.custody_assurance == "host_bound_only"
    assert bytes(loaded_v1.inspect_active_seed_reference()) == raw_seed
    loaded_v1.close()

    # 3. Startup validation emits VAULT_HOST_BOUND_ONLY warning in production without TPM2/external KEK
    prod_cfg = _valid_prod_config(tmp_path)
    prod_report = validate_startup_config(prod_cfg, role="api", check_models=False)
    assert prod_report.ok is True
    warn_codes = {f.code for f in prod_report.warnings}
    assert "VAULT_HOST_BOUND_ONLY" in warn_codes

    # Providing an external wrap key outside sentinel-data clears VAULT_HOST_BOUND_ONLY
    ext_key = tmp_path / "external" / "vault_wrap.key"
    _write_external_key_file(ext_key)
    monkeypatch.setenv("SENTINEL_VAULT_WRAP_KEY_FILE", str(ext_key))
    monkeypatch.setenv("SENTINEL_KEY_VAULT_DIR", str(tmp_path / "sentinel-data" / "secrets" / "key_vault"))
    secured_report = validate_startup_config(prod_cfg, role="api", check_models=False)
    assert secured_report.ok is True
    assert "VAULT_HOST_BOUND_ONLY" not in {f.code for f in secured_report.findings}

    # Co-located SENTINEL_VAULT_WRAP_KEY_FILE inside sentinel-data triggers an error in production
    bad_colocated = tmp_path / "sentinel-data" / "secrets" / "bad_wrap.key"
    _write_external_key_file(bad_colocated)
    monkeypatch.setenv("SENTINEL_VAULT_WRAP_KEY_FILE", str(bad_colocated))
    colocated_report = validate_startup_config(prod_cfg, role="api", check_models=False)
    assert colocated_report.ok is False
    assert "VAULT_WRAP_KEY_COLOCATED" in {f.code for f in colocated_report.errors}

    # Non-production environment does NOT emit VAULT_HOST_BOUND_ONLY
    monkeypatch.delenv("SENTINEL_VAULT_WRAP_KEY_FILE", raising=False)
    dev_cfg = SentinelConfig(
        environment="test",
        security={"secret_dir": str(tmp_path / "sentinel-data" / "secrets")},
    )
    dev_report = validate_startup_config(dev_cfg, role="api", check_models=False)
    assert "VAULT_HOST_BOUND_ONLY" not in {f.code for f in dev_report.findings}


# ---------------------------------------------------------------------------
# 5. sentinelctl vault status / rewrap / verify-recovery CLI Workflows
# ---------------------------------------------------------------------------


def test_sentinelctl_vault_cli_status_rewrap_audit_replay_and_verify_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import asyncio

    from sqlalchemy import select

    from sentinel.cli.sentinelctl import main as sentinelctl_main
    from sentinel.migrations.runner import run_migrations
    from sentinel.models.audit import AuditLog
    from sentinel.models.base import Base, get_engine, get_session
    from sentinel.models.tenant import Tenant

    monkeypatch.delenv("SENTINEL_VAULT_WRAP_KEY_FILE", raising=False)
    monkeypatch.delenv("SENTINEL_VAULT_WRAP_KEY", raising=False)
    monkeypatch.setenv("SENTINEL_VAULT_MACHINE_ID", "cli-vault-host-id-99")
    monkeypatch.setattr("sentinel.provenance.key_vault.probe_tpm2_capability", lambda: (False, False))

    vault_dir = tmp_path / "sentinel-data" / "secrets" / "key_vault"
    ext_key_1 = tmp_path / "run_secrets" / "vault_wrap_v1.key"
    wrong_key = tmp_path / "run_secrets" / "vault_wrap_wrong.key"
    _write_external_key_file(ext_key_1)
    _write_external_key_file(wrong_key)

    # Seed a migrated SQLite DB with a tenant to verify AuditLog-linked rewrap & replay
    db_path = tmp_path / "vault_audit.db"
    db_url = f"sqlite+aiosqlite:///{db_path.as_posix()}"

    async def _seed_db() -> None:
        engine = get_engine(db_url)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            await run_migrations(engine)
            async for session in get_session(engine):
                session.add(Tenant(id=1, name="VaultOps", slug="vault-ops"))
                await session.commit()
        finally:
            await engine.dispose()

    asyncio.run(_seed_db())

    # 1. Initialize vault in host_bound_only mode and inspect via `sentinelctl vault status --json`
    init_vault = KeyVault(key_dir=vault_dir, wrap_provider=HostBoundSoftwareWrapProvider())
    init_vault.rotate_epoch()
    init_vault.close()

    rc_status = sentinelctl_main(["vault", "status", "--key-dir", str(vault_dir), "--json"])
    assert rc_status == 0
    st_payload = json.loads(capsys.readouterr().out)
    assert st_payload["ok"] is True
    assert st_payload["custody_assurance"] == "host_bound_only"
    assert st_payload["backend_type"] == "host_bound_software_ratchet"
    assert st_payload["epoch_id"] == 1
    assert st_payload["epoch_count"] == 2

    sealed_before = (vault_dir / SEALED_STATE_FILENAME).read_bytes()

    # 2. `sentinelctl vault rewrap --dry-run` validates target without modifying sealed file
    rc_dry = sentinelctl_main([
        "vault",
        "rewrap",
        "--key-dir",
        str(vault_dir),
        "--new-wrap-key-file",
        str(ext_key_1),
        "--dry-run",
        "--execution-id",
        "exec-vault-dry-1",
        "--database-url",
        db_url,
        "--json",
    ])
    assert rc_dry == 0
    dry_payload = json.loads(capsys.readouterr().out)
    assert dry_payload["ok"] is True
    assert dry_payload["status"] == "dry_run"
    assert dry_payload["dry_run"] is True
    assert dry_payload["execution_id"] == "exec-vault-dry-1"
    assert dry_payload["audit_log_id"] is None
    assert dry_payload["current_custody_assurance"] == "host_bound_only"
    assert dry_payload["target_custody_assurance"] == "external_secret_kms"
    assert dry_payload["target_wrap_key_separated"] is True
    assert dry_payload["would_rewrap"] is True
    assert (vault_dir / SEALED_STATE_FILENAME).read_bytes() == sealed_before

    # 3. Live `sentinelctl vault rewrap` atomically upgrades custody, runs postcondition check & logs AuditLog
    rc_live = sentinelctl_main([
        "vault",
        "rewrap",
        "--key-dir",
        str(vault_dir),
        "--new-wrap-key-file",
        str(ext_key_1),
        "--execution-id",
        "exec-vault-live-1",
        "--database-url",
        db_url,
        "--json",
    ])
    assert rc_live == 0
    live_payload = json.loads(capsys.readouterr().out)
    assert live_payload["ok"] is True
    assert live_payload["status"] == "rewrapped"
    assert live_payload["dry_run"] is False
    assert live_payload["execution_id"] == "exec-vault-live-1"
    assert live_payload["idempotent_replay"] is False
    assert isinstance(live_payload["audit_log_id"], int)
    assert live_payload["previous_custody_assurance"] == "host_bound_only"
    assert live_payload["new_custody_assurance"] == "external_secret_kms"
    assert live_payload["postcondition_ok"] is True
    assert live_payload["postcondition_recovery"]["ok"] is True
    assert live_payload["epochs_preserved"] == 2
    sealed_after = (vault_dir / SEALED_STATE_FILENAME).read_bytes()
    assert sealed_after != sealed_before

    # 4. Replay with same --execution-id returns cached AuditLog outcome without mutating vault
    rc_replay = sentinelctl_main([
        "vault",
        "rewrap",
        "--key-dir",
        str(vault_dir),
        "--new-wrap-key-file",
        str(wrong_key),
        "--execution-id",
        "exec-vault-live-1",
        "--database-url",
        db_url,
        "--json",
    ])
    assert rc_replay == 0
    replay_payload = json.loads(capsys.readouterr().out)
    assert replay_payload["idempotent_replay"] is True
    assert replay_payload["audit_log_id"] == live_payload["audit_log_id"]
    assert replay_payload["execution_id"] == "exec-vault-live-1"
    assert (vault_dir / SEALED_STATE_FILENAME).read_bytes() == sealed_after

    async def _count_audits() -> int:
        engine = get_engine(db_url)
        try:
            async for session in get_session(engine):
                rows = (
                    await session.execute(
                        select(AuditLog).where(AuditLog.action == "cli.vault.rewrap")
                    )
                ).scalars().all()
                return len(rows)
        finally:
            await engine.dispose()
        return 0

    assert asyncio.run(_count_audits()) == 1

    # 5. Stage a backup copy and run `sentinelctl vault verify-recovery` (positive & negative proofs)
    backup_dir = tmp_path / "vault_backup_copy"
    shutil.copytree(vault_dir, backup_dir)

    rc_verify_ok = sentinelctl_main([
        "vault",
        "verify-recovery",
        "--backup-dir",
        str(backup_dir),
        "--wrap-key-file",
        str(ext_key_1),
        "--json",
    ])
    assert rc_verify_ok == 0
    verify_ok = json.loads(capsys.readouterr().out)
    assert verify_ok["ok"] is True
    assert verify_ok["custody_assurance"] == "external_secret_kms"
    assert verify_ok["epochs_verified"] == [0, 1]
    assert verify_ok["sign_verify_self_test_ok"] is True

    # Negative check: host-bound provider MUST fail closed on externally-wrapped backup
    rc_verify_host_fail = sentinelctl_main([
        "vault",
        "verify-recovery",
        "--backup-dir",
        str(backup_dir),
        "--provider",
        "host-bound",
        "--json",
    ])
    assert rc_verify_host_fail == 1
    verify_fail = json.loads(capsys.readouterr().out)
    assert verify_fail["ok"] is False

    # Negative check: wrong wrap key file MUST fail closed
    rc_verify_wrong_fail = sentinelctl_main([
        "vault",
        "verify-recovery",
        "--backup-dir",
        str(backup_dir),
        "--wrap-key-file",
        str(wrong_key),
        "--json",
    ])
    assert rc_verify_wrong_fail == 1
    verify_wrong = json.loads(capsys.readouterr().out)
    assert verify_wrong["ok"] is False
