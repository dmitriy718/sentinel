# Internal Customer Configuration

Use the dashboard for supported customer changes. Use environment variables or
the site YAML for deployment-level settings; record who changed what, when,
why, the previous value, and the verification result.

## Sensitive values

Camera credentials, provider tokens, JWT/encryption secrets, licenses, and <!-- gitleaks:allow -->
bootstrap passwords must not be committed, printed, or pasted into tickets.
Use the approved secret delivery mechanism and service-only filesystem modes.

## Administrator provisioning

For a new installation only:

```bash
python scripts/init_db.py
```

For automation, feed a strong password through standard input with
`--password-stdin`. Re-running provisioning does not change an existing
password. Existing-account recovery requires the approved recovery procedure or
a verified backup; direct database hash rewriting is unsupported.

## Camera configuration

Prefer **Scan for cameras** for local USB/laptop devices. Manually add a source
only after validating its type, address, codec, credentials, and site-network
policy. Record the measured resolution/FPS and camera purpose.

## Performance configuration

Change model, precision, input size, camera resolution, capture worker count, or
optional models one variable at a time. Benchmark detection quality and
resource behavior on the actual hardware. TensorRT engines are not portable.
