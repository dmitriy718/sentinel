# KeyVault Custody, Threat Model & Operator Procedures

Sentinel's cryptographic Root of Trust (`sentinel.provenance.key_vault.KeyVault` / `sentinel.security.hardware_rot.HardwareRootOfTrust`) seals forward-secure Ed25519 epoch seeds and the appliance MAC/tenant-KEK master root on disk inside `vault_state.sealed.json` (never writing plaintext Ed25519 PEM files).

This document defines the three explicit custody assurance tiers, the backup threat assumptions each tier satisfies (or does **not** satisfy), and the operational procedures for provisioning, live wrap-key rotation, and disaster-recovery verification.

---

## 1. Custody Assurance Tiers

`KeyVault` auto-selects the strongest configured wrap provider in strict priority order (`TPM2WrapProvider` -> `ExternalSecretWrapProvider` -> `HostBoundSoftwareWrapProvider`) and reports custody truthfully across `sentinelctl vault status`, `sentinelctl version`, `sentinelctl doctor`, startup validation, `/api/ready`, and `/api/system/readiness`.

| Tier (`custody_assurance`) | Provider / `backend_type` | `tpm2_active` / `tpm_sealed_active` | `wrap_key_separated` | `/api/ready` Status | Mechanism & Hardware/Secret Boundary |
| --- | --- | --- | --- | --- | --- |
| **`hardware_tpm2`** | `TPM2WrapProvider` (`tpm2_pcr_sealed`) | `true` | `true` | `ok` | TPM 2.0 ESAPI (`tpm2_pytss` via `/dev/tpmrm0` or `/dev/tpm0`) creates an ECC NIST-P256 primary SRK and seals an ephemeral AES-256-GCM wrapping key under a SHA-256 PCR policy bound to **PCR 0** (UEFI/firmware) and **PCR 7** (Secure Boot policy). Any PCR 0/7 mutation refuses unseal (`TPM2_RC_POLICY_FAIL`). |
| **`external_secret_kms`** | `ExternalSecretWrapProvider` (`external_secret_kek`) | `false` | `true` | `ok` | Derives the AES-256-GCM wrapping key via HKDF-SHA256 from an external >= 256-bit (32-byte) secret supplied via `SENTINEL_VAULT_WRAP_KEY_FILE` (recommended), `SENTINEL_VAULT_WRAP_KEY`, or programmatic `kms_unwrap_fn`. Optional host machine-id mixing is controlled by `SENTINEL_VAULT_BIND_MACHINE_ID` (default `true`; set `false` for portable cross-host KMS recovery). |
| **`host_bound_only`** | `HostBoundSoftwareWrapProvider` (`host_bound_software_ratchet`) | `false` | `false` | `warning` | Software fallback deriving the AES-256-GCM wrapping key solely via HKDF-SHA256 from the host machine-id (`/host/machine-id`, `/etc/machine-id`, `/var/lib/dbus/machine-id`, or `SENTINEL_VAULT_MACHINE_ID`) and `.vault_master_salt`. Emits `VAULT_HOST_BOUND_ONLY` startup warning in production. |

> **Honesty invariant:** Sentinel never reports `tpm2_active=true` or `tpm_sealed_active=true` merely because `/dev/tpmrm0` exists. `hardware_tpm2` is reported only when a live TPM 2.0 ESAPI seal/unseal round-trip succeeds.

---

## 2. Explicit Backup Threat Assumptions

### Why `host_bound_only` Does NOT Protect Against Copied Vault + `/etc/machine-id`

In `host_bound_only` mode, the AES-256-GCM wrapping key is computed deterministically as:

`wrap_key = HKDF-SHA256(ikm = machine_id, salt = .vault_master_salt, info = "sentinel-vault-aes256gcm-wrap-v1")`

Because `.vault_master_salt` and `vault_state.sealed.json` live together inside `sentinel-data/secrets/key_vault`, **an adversary who obtains a disk snapshot or backup containing both `sentinel-data` and the host's `/etc/machine-id` (for example, a full host image, VM snapshot, or container backup with host metadata) has every input needed to unseal the active epoch seed and appliance MAC root offline.**

`host_bound_only` still provides forward-secure epoch ratcheting (past zeroized epoch keys cannot be recovered from the current seed) and `mlock(2)` / in-place RAM zeroization, **but it does NOT provide off-host custody separation against backup or filesystem disclosure.**

### Why `SENTINEL_VAULT_WRAP_KEY_FILE` MUST Be Stored Outside `sentinel-data`

In `external_secret_kms` mode, security depends strictly on keeping the external Key-Encryption Key (KEK) in a separate custody domain from `sentinel-data`:

- **Required placement:** Store the wrap key file strictly outside `sentinel-data` and outside `SENTINEL_KEY_VAULT_DIR` — for example `/run/secrets/vault_wrap_key` mounted from Docker Secrets, Kubernetes CSI/Secret tmpfs, systemd `LoadCredential`, or an external KMS agent — and **exclude it from `sentinel-data` backup jobs**.
- **Why co-location breaks the threat model:** If `SENTINEL_VAULT_WRAP_KEY_FILE` is placed inside `sentinel-data/` or `sentinel-data/secrets/`, any routine `sentinel-data` backup snapshot captures both `vault_state.sealed.json` and the wrap key together, collapsing separation back to a single-factor compromise.
- **Active enforcement:** `ExternalSecretWrapProvider.validate_separation()` and `sentinel.startup_validation.validate_startup_config()` detect co-located paths inside `sentinel-data` or `key_vault`. In `production`, startup validation fails closed with `VAULT_WRAP_KEY_COLOCATED` and `KeyVault` raises `KeyVaultError`.
- **Proven separation guarantee:** When `SENTINEL_VAULT_WRAP_KEY_FILE` is stored outside `sentinel-data`, an attacker possessing both a complete copy of `sentinel-data/secrets/key_vault` and `/etc/machine-id` cannot unseal the vault; AEAD decryption fails with `InvalidTag` / `KeyVaultError`.

---

## 3. Provisioning Procedures

### Option A: Provision `external_secret_kms` (Recommended for Appliances Without TPM 2.0)

1. Generate a 256-bit (32-byte) or 512-bit random wrap key **outside** `sentinel-data` with restricted permissions:
   ```bash
   sudo install -d -m 0700 /run/secrets
   head -c 32 /dev/urandom | sudo tee /run/secrets/vault_wrap_key >/dev/null
   sudo chmod 0400 /run/secrets/vault_wrap_key
   ```
   Store an encrypted offline recovery copy of this KEK in your organization's KMS / HSM / break-glass secret manager (never inside `sentinel-data` backups).

2. Configure the Sentinel runtime environment:
   ```bash
   export SENTINEL_VAULT_WRAP_KEY_FILE=/run/secrets/vault_wrap_key
   # Optional: set to false for portable cross-host recovery onto replacement hardware
   # export SENTINEL_VAULT_BIND_MACHINE_ID=false
   ```

3. For a fresh deployment, start Sentinel or inspect status directly:
   ```bash
   sentinelctl vault status --json
   sentinelctl doctor --json
   ```
   Confirm `"custody_assurance": "external_secret_kms"`, `"wrap_key_separated": true`, and `"status": "ok"` on `GET /api/ready` (`checks.key_vault`).

   For an **existing** deployment migrating from `host_bound_only`, run `sentinelctl vault rewrap` (Section 4) before restarting services with `SENTINEL_VAULT_WRAP_KEY_FILE`.

### Option B: Provision `hardware_tpm2` (PCR 0/7 Hardware Sealing)

1. Ensure the host provides a TPM 2.0 resource manager device (`/dev/tpmrm0` preferred, or `/dev/tpm0`) with read/write access for the Sentinel service user and install `tpm2-pytss`.
2. In containerized deployments, pass `/dev/tpmrm0` into the Sentinel container (`devices: ["/dev/tpmrm0:/dev/tpmrm0"]`).
3. Verify live TPM 2.0 custody:
   ```bash
   sentinelctl vault status --json
   ```
   Confirm `"custody_assurance": "hardware_tpm2"`, `"backend_type": "tpm2_pcr_sealed"`, `"tpm_sealed_active": true`, and `"pcr_indices": [0, 7]`.
4. Confirm `GET /api/ready` reports `checks.key_vault.status == "ok"` and `checks.key_vault.tpm2_active == true`.

> **Firmware / Secure Boot upgrade note:** Because `TPM2WrapProvider` binds the sealed blob to PCRs `0` and `7`, planned UEFI firmware or Secure Boot key-database updates will change PCR 0/7 measurements. Before applying firmware updates, either rewrap temporarily to an external escrow KEK (`sentinelctl vault rewrap --new-wrap-key-file ...`) and rewrap back to `--target-provider tpm2` after reboot, or ensure your DR procedure covers re-sealing.

---

## 4. Live Wrap-Key Upgrade & Rotation (`sentinelctl vault rewrap`)

`sentinelctl vault rewrap` invokes `KeyVault.rewrap_sealed_state(...)` to atomically re-seal active vault state under a new wrap provider with **zero epoch loss** (all historical public keys in `epoch_ledger.json` remain valid), in-memory zeroization of retired key material, atomic `.tmp` + `fsync` + `os.replace` under `flock`, an immediate post-write `KeyVault.verify_recovery(...)` postcondition check, and `AuditLog`-linked idempotent outcome persistence when `--execution-id` is supplied.

### Step 1: Dry-Run Preview (Read-Only)

Upgrade from `host_bound_only` to an external KEK (or rotate from `kek_v1` to `kek_v2`):

```bash
# Upgrade host_bound_only -> external_secret_kms (current provider auto-detected from sealed state)
sentinelctl vault rewrap \
  --new-wrap-key-file /run/secrets/vault_wrap_key_v2 \
  --dry-run \
  --execution-id vault-rot-2026-q4 \
  --json

# Key-to-key rotation (external KEK v1 -> external KEK v2)
sentinelctl vault rewrap \
  --current-wrap-key-file /run/secrets/vault_wrap_key_v1 \
  --new-wrap-key-file /run/secrets/vault_wrap_key_v2 \
  --dry-run \
  --execution-id vault-rot-2026-q4 \
  --json
```

Verify `"status": "dry_run"`, `"would_rewrap": true`, `"target_custody_assurance": "external_secret_kms"`, and `"target_wrap_key_separated": true`. No files are modified on disk.

### Step 2: Execute Live Atomic Rewrap

```bash
sentinelctl vault rewrap \
  --current-wrap-key-file /run/secrets/vault_wrap_key_v1 \
  --new-wrap-key-file /run/secrets/vault_wrap_key_v2 \
  --execution-id vault-rot-2026-q4 \
  --json
```

Verify the JSON outcome:
- `"ok": true`
- `"status": "rewrapped"`
- `"roundtrip_verified": true`
- `"postcondition_ok": true`
- `"postcondition_recovery.sign_verify_self_test_ok": true`
- `"audit_log_id"` recorded (re-running with the same `--execution-id` returns `"idempotent_replay": true` without re-mutating the vault).

### Step 3: Cut Over Service Configuration & Retire Old KEK

1. Point `SENTINEL_VAULT_WRAP_KEY_FILE` in your service unit / Compose secret mount to `/run/secrets/vault_wrap_key_v2` and reload/restart Sentinel services.
2. Confirm `sentinelctl vault status --json` and `GET /api/ready` report healthy custody.
3. Run a recovery drill (Section 5) confirming the new KEK unseals a fresh backup and the retired KEK fails closed, then securely shred the retired key file (`shred -u`).

---

## 5. Disaster Recovery (DR) Verification Drill (`sentinelctl vault verify-recovery`)

Run this non-destructive DR drill after every provisioning, wrap-key rotation, and on a recurring schedule (for example, monthly) against a staged backup copy of `key_vault`. `KeyVault.verify_recovery()` copies the backup into an isolated temporary directory, unseals it under the supplied wrap provider, validates the entire `epoch_ledger.json` Ed25519 fingerprint chain, and runs a live sign/verify self-test without modifying the backup or production vault.

### Step 1: Stage Backup Copy

```bash
cp -a /path/to/backup/secrets/key_vault /tmp/dr_drill_key_vault
```

### Step 2: Positive Recovery Verification (With External KEK or TPM 2.0)

```bash
# External wrap key verification (add --no-bind-machine-id for portable KMS backups)
sentinelctl vault verify-recovery \
  --backup-dir /tmp/dr_drill_key_vault \
  --wrap-key-file /run/secrets/vault_wrap_key_v2 \
  --json

# TPM 2.0 verification on target hardware
sentinelctl vault verify-recovery \
  --backup-dir /tmp/dr_drill_key_vault \
  --provider tpm2 \
  --pcr-indices 0,7 \
  --json
```

Confirm exit code `0` and JSON fields:
- `"ok": true`
- `"sign_verify_self_test_ok": true`
- `"custody_assurance"` matches expected tier (`"external_secret_kms"` or `"hardware_tpm2"`)
- `"epochs_verified"` includes all expected historical epochs up to `"current_epoch_id"`.

### Step 3: Negative Separation Proof (Without External KEK)

Confirm that the staged backup **cannot** be unsealed by host machine-id alone:

```bash
sentinelctl vault verify-recovery \
  --backup-dir /tmp/dr_drill_key_vault \
  --provider host-bound \
  --json
```

Confirm exit code `1` and `"ok": false` (AEAD authentication failure). Clean up `/tmp/dr_drill_key_vault` when the drill completes.
