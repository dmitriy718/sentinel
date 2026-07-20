# Sentinel Engineering Standards

Sentinel 2.x is a local-first camera analytics application supporting Windows
and Linux on AMD64 and ARM64, including NVIDIA Jetson edge targets.

## Non-negotiable invariants

- Preserve role, tenant, ownership, media, and platform-admin boundaries.
- Keep secrets, tokens, passwords, camera credentials, and private URLs out of
  source, arguments, logs, and support artifacts.
- Bound memory, queues, retries, network responses, subprocesses, and timeouts.
- Keep startup free of implicit model or dependency downloads.
- Degrade optional capabilities explicitly without taking down core service.
- Maintain one shared model with isolated per-camera state.
- Use additive, idempotent, transactional migrations.
- Keep core service dependencies separate from inference dependencies.
- Resolve and test production packages on AMD64 and ARM64.
- Measure image size and representative edge memory/thermal behavior.

## Change requirements

Add regression tests for fixes and feature tests for new behavior. Run the
backend, dashboard, marketing, Compose, Docker smoke, and shell checks described
in `docs/DEVELOPMENT.md`. Do not weaken a control or test merely to make a check
pass.

Use Semantic Versioning from `sentinel/version.py`; synchronize shipped package
versions. Update `CHANGELOG.md`, a `docs/releases/` note, and every affected
operator/customer document.

Do not automatically push, deploy, rewrite unrelated user changes, or assume a
Jetson is attached. A target-specific production claim requires target-specific
evidence.
