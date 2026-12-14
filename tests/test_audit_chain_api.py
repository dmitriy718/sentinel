"""API integration tests for Merkle Audit Chain and SEI Watermarking endpoints."""

import base64
import hashlib
import pytest
from sentinel.security.sei_watermark import global_sei_watermarker


@pytest.mark.asyncio
async def test_audit_chain_api_lifecycle(authed_client):
    # 1. Users cannot append arbitrary entries; only Sentinel writes the chain.
    rec_res = await authed_client.post(
        "/api/audit/chain/record",
        json={"action": "camera.update_profile", "payload": {"param": 1}},
    )
    assert rec_res.status_code in (404, 405)

    # A footage change request writes requested/approved/quorum blocks.
    change = await authed_client.put("/api/settings/system", json={"retention_days": 10})
    assert change.status_code == 200
    assert change.json()["status"] == "scheduled"

    # 2. List audit blocks
    list_res = await authed_client.get("/api/audit/chain/blocks?limit=10")
    assert list_res.status_code == 200
    blocks = list_res.json()["blocks"]
    assert len(blocks) >= 3

    # 3. Verify audit chain
    verify_res = await authed_client.get("/api/audit/chain/verify")
    assert verify_res.status_code == 200
    assert verify_res.json()["valid"] is True

    # 4. Generate inclusion proof for sequence 1
    proof_res = await authed_client.get("/api/audit/chain/proof/1")
    assert proof_res.status_code == 200
    proof_data = proof_res.json()
    assert proof_data["valid"] is True
    assert "proof_path" in proof_data

    # 5. Seal epoch
    seal_res = await authed_client.post(
        "/api/audit/chain/seal",
        json={"start_sequence": 1, "end_sequence": 3},
    )
    assert seal_res.status_code == 200
    seal_data = seal_res.json()
    assert len(seal_data["merkle_root"]) == 64
    assert "signature_base64" in seal_data

    # 6. Verify SEI video watermark endpoint
    dummy_frame = b"\x00\x00\x00\x01\x65\x88\x12\x34\x56\x78"
    f_hash = hashlib.sha256(dummy_frame).hexdigest()
    sei_nal = global_sei_watermarker.create_sei_nal(camera_id=1, frame_hash=f_hash)
    video_bitstream = sei_nal + dummy_frame
    video_b64 = base64.b64encode(video_bitstream).decode("ascii")

    wm_verify_res = await authed_client.post(
        "/api/audit/chain/watermark/verify",
        json={"video_base64": video_b64},
    )
    assert wm_verify_res.status_code == 200
    wm_data = wm_verify_res.json()
    assert wm_data["watermarks_found"] >= 1
    assert wm_data["all_valid"] is True
