# Sentinel 2.3.0 Release Checklist

Validation date: 2026-07-20

Detailed commands, measurements, and the one external target gate are recorded
in `docs/releases/2.3.0-validation.md`.

## Code and data

- [x] Version follows Semantic Versioning and is synchronized at 2.3.0.
- [x] Database migrations are idempotent and tested from the prior schema.
- [x] Tenant, role, media, session, and platform-admin boundaries have
      regression tests.
- [x] Assigned-password sessions are API-gated until password replacement;
      replacement revokes sessions and rejects password reuse.
- [x] Error paths are sanitized and do not return secrets, local paths, or
      credentials.
- [x] Buffers, queues, retries, subprocesses, network reads, and exports are
      bounded.

## Edge and architecture

- [x] Core and inference dependency locks resolve for AMD64 and ARM64.
- [x] Core and inference image sizes are recorded for both architectures.
- [x] Generic AMD64 and ARM64 images build and smoke-import under read-only
      roots.
- [ ] The JetPack 6.1 iGPU image must still be built and exercised on a physical
      Jetson. AMD64-hosted ARM64 emulation cannot validate CUDA, CSI, thermal
      behavior, NVIDIA runtime integration, or reboot persistence.
- [x] The workstation runtime loads one verified model shared across cameras.
- [x] Recommendation policy covers accelerator memory, architecture, host
      memory, and enabled-camera density with conservative Jetson/ARM paths.
- [x] The exact recommended RTX model is provisioned, verified, loaded, and
      measured against a current camera frame.
- [x] Workstation storage, live camera, sustained-load, high-memory restart,
      and reconnect/recovery checks pass.
- [ ] Complete the documented 60-minute thermal, camera-interruption, and reboot
      soak on the target Jetson before certifying that hardware profile.
- [x] Optional large face and natural-language models remain capability-gated
      and opt-in.

## Supply chain and security

- [x] Python compilation/Ruff and npm audits are reviewed.
- [x] Container bases and third-party service images are pinned by digest.
- [x] Model origin, acquisition method, license, checksum, and provenance are
      recorded and runtime-verified.
- [x] Pinned model downloads reject non-HTTPS origins, unexpected hosts,
      oversized payloads, exact-size mismatches, and digest mismatches.
- [x] TLS configuration, secret handling, license behavior, backup verification,
      tamper rejection, and restore procedures are tested.
- [x] The repository and images contain no temporary credentials or development
      secrets. The user-requested `admin@sentinel.com` / `admin` credential is
      confined to this local demonstration database and is not a production
      bootstrap default.

## Product and documentation

- [x] Backend, dashboard, and marketing tests, lint, and builds pass.
- [x] Default, local-camera, and Jetson Compose renderings pass.
- [x] Changelog and release notes list the features, fixes, migrations, and
      known target limitation.
- [x] All eleven camera templates remain discoverable; unavailable templates
      have accurate hardware/module reasons and fail closed on mutation.
- [x] The in-product Knowledge Base covers every route, Settings subsection,
      model/precision decision, and primary recovery workflow.
- [x] Every editable Settings subsection blocks section changes and browser
      unload while its values differ from the saved baseline; save and explicit
      discard paths have regression coverage.
- [x] Quick start, technical reference, troubleshooting, ARM64 guide, platform
      matrix, and recovery instructions match observable behavior.
- [x] Marketing statements are traceable to implemented behavior and avoid
      fabricated customers, benchmarks, demand, certifications, or pricing.
- [x] Backup verification and an isolated restore drill pass.

## Release decision

The generic AMD64/ARM64 software release and this Windows laptop demo satisfy
their release gates. Physical Jetson production certification remains open and
must not be inferred from emulation; the exact on-device procedure is in
`docs/ARM64_JETSON_DEPLOYMENT.md`.
