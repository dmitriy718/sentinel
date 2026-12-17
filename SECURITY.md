# Security Policy

Security is foundational to Sentinel. Please read the full threat model and operational security architecture in [`docs/SECURITY.md`](docs/SECURITY.md) and [`docs/EVIDENCE_INTEGRITY.md`](docs/EVIDENCE_INTEGRITY.md).

## Supported Versions

| Version | Supported |
|---|---|
| `4.0.x` | Yes (active support & security updates) |
| `3.0.x` | Critical security fixes during migration |
| `< 3.0` | End of life — upgrade to `4.0.0` |

## Reporting a Vulnerability

**Do not open public GitHub issues for undisclosed security vulnerabilities, credential leaks, or cryptographic flaws.**

Instead, please report security issues privately using **GitHub Security Advisories** ("Report a vulnerability" under the repository's **Security** tab) with:
- Component path, reproduction steps, and potential impact
- Affected Sentinel version and deployment profile (`amd64` Docker, `arm64` Jetson, or bare metal)

We aim to acknowledge reports within 48 hours and coordinate remediation and advisory publication cleanly.
