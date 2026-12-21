#!/usr/bin/env python3
"""Generate deterministic CycloneDX SBOM, SHA256SUMS.txt, and optional Ed25519 signature."""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import os
import re
import sys
from collections.abc import Sequence
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sentinel.version import __version__  # noqa: E402

PYTHON_LOCKFILES: tuple[str, ...] = (
    "requirements-core.lock",
    "requirements-inference-amd64.lock",
    "requirements-jetson.lock",
)

NPM_LOCKFILES: tuple[str, ...] = (
    "frontend/package-lock.json",
    "web/package-lock.json",
)

_PY_REQ_RE = re.compile(r"^([A-Za-z0-9._-]+)==([A-Za-z0-9._+-]+)")
_SHA256_HASH_RE = re.compile(r"--hash=sha256:([0-9a-f]{64})")
_EXCLUDED_SUM_FILENAMES = frozenset({"SHA256SUMS.txt", "SHA256SUMS.txt.sig", "SHA256SUMS.txt.pub"})
_EXCLUDED_SUM_SUFFIXES = (".sig", ".pub", ".asc")


def sha256_file(path: Path) -> str:
    """Compute lowercase hexadecimal SHA-256 digest of ``path``."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_epoch(source_date_epoch: int | None) -> int:
    if source_date_epoch is not None:
        return int(source_date_epoch)
    env_val = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    if env_val.isdigit():
        return int(env_val)
    return 0


def _iso_utc(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_python_lockfile(path: Path, rel_path: str) -> list[dict[str, Any]]:
    """Extract deterministic PyPI components from a uv/pip-compile hashed lockfile."""
    if not path.is_file():
        return []
    components: list[dict[str, Any]] = []
    current_name: str | None = None
    current_ver: str | None = None
    current_hashes: list[str] = []

    def _flush() -> None:
        nonlocal current_name, current_ver, current_hashes
        if current_name and current_ver:
            norm_name = current_name.lower()
            purl = f"pkg:pypi/{quote(norm_name, safe='-_.')}@{quote(current_ver, safe='-_.+')}"
            entry: dict[str, Any] = {
                "type": "library",
                "name": norm_name,
                "version": current_ver,
                "purl": purl,
                "properties": [{"name": "sentinel:lockfile", "value": rel_path}],
            }
            if current_hashes:
                entry["hashes"] = [
                    {"alg": "SHA-256", "content": h}
                    for h in sorted(set(current_hashes))[:1]
                ]
            components.append(entry)
        current_name = None
        current_ver = None
        current_hashes = []

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not raw_line[0].isspace():
            _flush()
            match = _PY_REQ_RE.match(stripped)
            if match:
                current_name = match.group(1)
                current_ver = match.group(2)
                current_hashes.extend(_SHA256_HASH_RE.findall(stripped))
        elif current_name:
            current_hashes.extend(_SHA256_HASH_RE.findall(stripped))
    _flush()
    return components


def _parse_npm_lockfile(path: Path, rel_path: str) -> list[dict[str, Any]]:
    """Extract deterministic npm components from a package-lock.json v2/v3 file."""
    if not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    packages = data.get("packages") or {}
    if not isinstance(packages, dict):
        return []

    components: list[dict[str, Any]] = []
    for pkg_key, meta in packages.items():
        if not pkg_key or not isinstance(meta, dict):
            continue
        if "node_modules/" not in pkg_key:
            continue
        name = pkg_key.rsplit("node_modules/", 1)[-1]
        version = str(meta.get("version") or "").strip()
        if not name or not version:
            continue
        if name.startswith("@") and "/" in name:
            scope, pkg_name = name.split("/", 1)
            purl = f"pkg:npm/{quote(scope, safe='@')}/{quote(pkg_name, safe='-_.')}@{quote(version, safe='-_.+')}"
        else:
            purl = f"pkg:npm/{quote(name, safe='-_.')}@{quote(version, safe='-_.+')}"
        entry: dict[str, Any] = {
            "type": "library",
            "name": name,
            "version": version,
            "purl": purl,
            "properties": [{"name": "sentinel:lockfile", "value": rel_path}],
        }
        integrity = str(meta.get("integrity") or "")
        if integrity.startswith("sha512-"):
            with suppress(ValueError, binascii.Error):
                raw_digest = base64.b64decode(integrity.removeprefix("sha512-")).hex()
                entry["hashes"] = [{"alg": "SHA-512", "content": raw_digest}]
        components.append(entry)
    return components


def build_cyclonedx_sbom(
    root: Path = ROOT,
    *,
    version: str = __version__,
    source_date_epoch: int | None = None,
) -> dict[str, Any]:
    """Build a deterministic CycloneDX 1.5 JSON SBOM from pinned Python and npm lockfiles."""
    epoch = _resolve_epoch(source_date_epoch)
    merged: dict[str, dict[str, Any]] = {}

    raw_entries: list[dict[str, Any]] = []
    for rel in PYTHON_LOCKFILES:
        raw_entries.extend(_parse_python_lockfile(root / rel, rel))
    for rel in NPM_LOCKFILES:
        raw_entries.extend(_parse_npm_lockfile(root / rel, rel))

    for item in raw_entries:
        purl = item["purl"]
        if purl not in merged:
            merged[purl] = item
        else:
            existing_props = merged[purl].setdefault("properties", [])
            existing_vals = {(p["name"], p["value"]) for p in existing_props}
            for prop in item.get("properties", []):
                key = (prop["name"], prop["value"])
                if key not in existing_vals:
                    existing_props.append(prop)
                    existing_vals.add(key)
            existing_props.sort(key=lambda p: (p["name"], p["value"]))
            if "hashes" not in merged[purl] and "hashes" in item:
                merged[purl]["hashes"] = item["hashes"]

    components = [merged[k] for k in sorted(merged)]
    serial_seed = hashlib.sha256(
        f"sentinel:{version}:{len(components)}:{epoch}".encode()
    ).hexdigest()
    serial_uuid = (
        f"{serial_seed[0:8]}-{serial_seed[8:12]}-5{serial_seed[13:16]}-"
        f"a{serial_seed[17:20]}-{serial_seed[20:32]}"
    )

    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": f"urn:uuid:{serial_uuid}",
        "version": 1,
        "metadata": {
            "timestamp": _iso_utc(epoch),
            "tools": [
                {
                    "vendor": "Horizon Services",
                    "name": "sentinel-release-manifest",
                    "version": version,
                }
            ],
            "component": {
                "type": "application",
                "name": "sentinel",
                "version": version,
                "purl": f"pkg:pypi/sentinel@{quote(version, safe='-_.+')}",
                "licenses": [{"license": {"id": "AGPL-3.0-or-later"}}],
            },
        },
        "components": components,
    }


def write_cyclonedx_sbom(
    out_dir: Path,
    *,
    root: Path = ROOT,
    version: str = __version__,
    source_date_epoch: int | None = None,
) -> Path:
    """Write deterministic ``sentinel-<version>-sbom.cdx.json`` into ``out_dir``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    sbom = build_cyclonedx_sbom(root=root, version=version, source_date_epoch=source_date_epoch)
    sbom_path = out_dir / f"sentinel-{version}-sbom.cdx.json"
    sbom_path.write_text(
        json.dumps(sbom, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return sbom_path


def write_sha256sums(dist_dir: Path, *, output_name: str = "SHA256SUMS.txt") -> Path:
    """Write deterministic GNU ``sha256sum`` manifest for all release artifacts in ``dist_dir``."""
    dist_dir.mkdir(parents=True, exist_ok=True)
    artifacts = sorted(
        (
            p
            for p in dist_dir.iterdir()
            if p.is_file()
            and p.name != output_name
            and p.name not in _EXCLUDED_SUM_FILENAMES
            and not p.name.endswith(_EXCLUDED_SUM_SUFFIXES)
        ),
        key=lambda p: p.name,
    )
    if not artifacts:
        raise RuntimeError(f"No release artifacts found in {dist_dir} to checksum")
    lines = [f"{sha256_file(p)}  {p.name}" for p in artifacts]
    sums_path = dist_dir / output_name
    sums_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return sums_path


def generate_ed25519_keypair_pem() -> tuple[bytes, bytes]:
    """Generate an Ed25519 keypair as ``(private_pem, public_pem)`` bytes."""
    priv = Ed25519PrivateKey.generate()
    priv_pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    pub_pem = priv.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return priv_pem, pub_pem


def sign_manifest_ed25519(sums_path: Path, private_key_pem: bytes) -> tuple[Path, Path]:
    """Sign ``sums_path`` bytes using an Ed25519 private key PEM, writing ``.sig`` and ``.pub``."""
    key = serialization.load_pem_private_key(private_key_pem, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise TypeError("Release signing key must be an Ed25519 private key")

    payload = sums_path.read_bytes()
    signature = key.sign(payload)
    sig_path = sums_path.with_name(f"{sums_path.name}.sig")
    pub_path = sums_path.with_name(f"{sums_path.name}.pub")

    sig_path.write_text(base64.b64encode(signature).decode("ascii") + "\n", encoding="utf-8")
    pub_pem = key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    pub_path.write_bytes(pub_pem)
    return sig_path, pub_path


def verify_manifest_ed25519(sums_path: Path, sig_path: Path, pub_path: Path) -> bool:
    """Verify an Ed25519 signature over ``sums_path``; return True iff valid."""
    pub = serialization.load_pem_public_key(pub_path.read_bytes())
    if not isinstance(pub, Ed25519PublicKey):
        return False
    try:
        sig_bytes = base64.b64decode(sig_path.read_text(encoding="utf-8").strip(), validate=True)
        pub.verify(sig_bytes, sums_path.read_bytes())
        return True
    except (InvalidSignature, ValueError):
        return False


def generate_release_manifest(
    dist_dir: Path,
    *,
    root: Path = ROOT,
    version: str = __version__,
    source_date_epoch: int | None = None,
    signing_key_pem: bytes | None = None,
    require_signature: bool = False,
) -> dict[str, Path]:
    """Build CycloneDX SBOM, SHA256SUMS.txt, and optional (or required) Ed25519 signature."""
    if require_signature and signing_key_pem is None:
        raise RuntimeError(
            "Ed25519 release signing key is required (--require-signature) "
            "but no signing key was provided"
        )
    sbom_path = write_cyclonedx_sbom(
        dist_dir,
        root=root,
        version=version,
        source_date_epoch=source_date_epoch,
    )
    sums_path = write_sha256sums(dist_dir, output_name="SHA256SUMS.txt")
    outputs: dict[str, Path] = {
        "sbom": sbom_path,
        "sha256sums": sums_path,
    }
    if signing_key_pem is not None:
        sig_path, pub_path = sign_manifest_ed25519(sums_path, signing_key_pem)
        outputs["signature"] = sig_path
        outputs["public_key"] = pub_path
    return outputs


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dist-dir",
        type=Path,
        required=True,
        help="Directory containing built release artifacts.",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=ROOT,
        help="Repository root directory containing lockfiles (default: repo root).",
    )
    parser.add_argument(
        "--version",
        default=__version__,
        help="Release version string (default: sentinel.version.__version__).",
    )
    parser.add_argument(
        "--source-date-epoch",
        type=int,
        default=None,
        help="Deterministic UNIX epoch timestamp (defaults to SOURCE_DATE_EPOCH or 0).",
    )
    parser.add_argument(
        "--signing-key",
        type=Path,
        default=None,
        help="Path to Ed25519 private key PEM file for signing SHA256SUMS.txt.",
    )
    parser.add_argument(
        "--signing-key-env",
        default="SENTINEL_RELEASE_SIGNING_KEY_PEM",
        help="Environment variable containing Ed25519 private key PEM (used if --signing-key omitted).",
    )
    parser.add_argument(
        "--require-signature",
        action="store_true",
        help="Fail closed with non-zero exit status when no Ed25519 signing key is provided.",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Verify SHA256SUMS.txt.sig against SHA256SUMS.txt and SHA256SUMS.txt.pub.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    dist_dir = args.dist_dir.resolve()

    if args.verify:
        sums_path = dist_dir / "SHA256SUMS.txt"
        sig_path = dist_dir / "SHA256SUMS.txt.sig"
        pub_path = dist_dir / "SHA256SUMS.txt.pub"
        if not verify_manifest_ed25519(sums_path, sig_path, pub_path):
            print("Ed25519 signature verification FAILED", file=sys.stderr)
            return 1
        print(f"Ed25519 signature verified for {sums_path.name}")
        return 0

    signing_key_pem: bytes | None = None
    if args.signing_key is not None:
        signing_key_pem = args.signing_key.read_bytes()
    elif args.signing_key_env:
        env_pem = os.environ.get(args.signing_key_env, "").strip()
        if env_pem:
            signing_key_pem = env_pem.encode("utf-8")

    if args.require_signature and signing_key_pem is None:
        print(
            f"Ed25519 release signing key is required (--require-signature) "
            f"but neither --signing-key nor {args.signing_key_env} was provided",
            file=sys.stderr,
        )
        return 1

    outputs = generate_release_manifest(
        dist_dir,
        root=args.root.resolve(),
        version=args.version,
        source_date_epoch=args.source_date_epoch,
        signing_key_pem=signing_key_pem,
        require_signature=args.require_signature,
    )
    print(f"Generated release manifest artifacts in {dist_dir}:")
    for label, path in outputs.items():
        print(f"  - {label}: {path.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
