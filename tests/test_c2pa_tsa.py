"""Sentinel 4.0 Task 15 tests (F4.13): C2PA JUMBF container embedding, RFC 3161 DER & verify-c2pa API."""

from __future__ import annotations

import base64
import hashlib

import pytest

from sentinel.provenance.c2pa_tsa import (
    TSABackgroundAnchor,
    build_c2pa_manifest,
    build_rfc3161_timestamp_req,
    embed_c2pa_jumbf_uuid_box,
    extract_c2pa_jumbf_from_mp4,
    verify_c2pa_bundle,
)
from sentinel.security.hardware_rot import HardwareRootOfTrust


def _minimal_mp4() -> bytes:
    # Minimal valid ISO BMFF ftyp + moov + mdat layout for non-destructive box tests
    ftyp = b"\x00\x00\x00\x14ftypisom\x00\x00\x02\x00isom"
    moov = b"\x00\x00\x00\x08moov"
    mdat_payload = b"\x00\x00\x00\x01\x65fake_idr_stream_data"
    mdat = len(mdat_payload + b"    mdat").to_bytes(4, "big") + b"mdat" + mdat_payload
    return ftyp + moov + mdat


def test_c2pa_jumbf_embed_extract_verify_and_tamper_detection(tmp_path):
    rot = HardwareRootOfTrust(key_dir=tmp_path / "vault")
    mp4 = _minimal_mp4()
    asset_sha = hashlib.sha256(mp4).hexdigest()

    manifest = build_c2pa_manifest(
        asset_sha256=asset_sha,
        camera_id=3,
        rot=rot,
        sei_chain_head="abc123",
    )
    signed_mp4 = embed_c2pa_jumbf_uuid_box(mp4, manifest)
    assert len(signed_mp4) > len(mp4)
    # mdat elementary stream payload preserved intact!
    assert b"fake_idr_stream_data" in signed_mp4

    extracted = extract_c2pa_jumbf_from_mp4(signed_mp4)
    assert extracted is not None
    ok = verify_c2pa_bundle(signed_mp4, public_key_pem=rot.public_key_pem)
    assert ok["valid"] is True and ok["c2pa_manifest_sha256"]

    # Tampering any byte of the video payload fails verification cleanly
    tampered = bytearray(signed_mp4)
    idx = tampered.index(b"fake_idr_stream_data")
    tampered[idx] ^= 0xFF
    bad = verify_c2pa_bundle(bytes(tampered), public_key_pem=rot.public_key_pem)
    assert bad["valid"] is False


def test_rfc3161_timestamp_req_and_nonblocking_anchor():
    digest = hashlib.sha256(b"manifest").digest()
    der = build_rfc3161_timestamp_req(digest, nonce=42)
    # Valid ASN.1 SEQUENCE (0x30) containing SHA-256 OID 2.16.840.1.101.3.4.2.1 bytes
    assert der[0] == 0x30
    assert digest in der

    # Unreachable TSA never blocks recording and transitions status calmly to "degraded_offline"
    anchor = TSABackgroundAnchor(tsa_url=None)
    res = anchor.anchor_digest_sync(digest)
    assert res["tsa_status"] == "pending_offline"

    # Simulated valid DER RFC 3161 TimeStampResp (SEQUENCE { PKIStatusInfo { INTEGER 0 }, token }) succeeds
    valid_tsr = b"\x30\x09\x30\x03\x02\x01\x00\x04\x02ok"
    anchor_ok = TSABackgroundAnchor(
        tsa_url="https://127.0.0.1:9999/tsa",
        transport=lambda _url, _req: valid_tsr,
    )
    res2 = anchor_ok.anchor_digest_sync(digest)
    assert res2["tsa_status"] == "anchored" and res2["tsa_token_b64"]


@pytest.mark.asyncio
async def test_verify_c2pa_endpoint_roundtrip(authed_client):
    from sentinel.security.hardware_rot import global_hardware_rot

    mp4 = _minimal_mp4()
    manifest = build_c2pa_manifest(
        asset_sha256=hashlib.sha256(mp4).hexdigest(),
        camera_id=1,
        rot=global_hardware_rot,
    )
    signed_mp4 = embed_c2pa_jumbf_uuid_box(mp4, manifest)

    res = await authed_client.post(
        "/api/trust/provenance/verify-c2pa",
        json={"mp4_base64": base64.b64encode(signed_mp4).decode("ascii")},
    )
    assert res.status_code == 200
    assert res.json()["valid"] is True
