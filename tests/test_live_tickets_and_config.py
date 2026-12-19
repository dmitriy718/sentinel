"""Stream tickets, transient-backed previews, configuration and Compose."""

from __future__ import annotations

import time
from pathlib import Path

import fakeredis
import fakeredis.aioredis
import pytest
import redis as redis_lib
import yaml

from sentinel.api import stream
from sentinel.config import RedisConfig, SentinelConfig
from sentinel.services import live_metrics, session_revocation
from sentinel.utils import transient_redis

ROOT = Path(__file__).resolve().parent.parent


class _Down:
    def __getattr__(self, _name):
        def fail(*_a, **_k):
            raise redis_lib.ConnectionError("down")

        return fail


@pytest.fixture
def main_redis(monkeypatch):
    server = fakeredis.FakeServer()
    monkeypatch.setattr(stream, "ticket_redis", lambda: fakeredis.FakeRedis(server=server))
    stream.local_tickets.clear()
    return fakeredis.FakeRedis(server=server)


@pytest.fixture
def transient(monkeypatch):
    server = fakeredis.FakeServer()
    monkeypatch.setattr(
        stream, "get_transient_redis_async", lambda **_k: fakeredis.aioredis.FakeRedis(server=server)
    )
    return fakeredis.FakeRedis(server=server)


# ── tickets ───────────────────────────────────────────────────────────────


def test_live_tickets_are_consumed_atomically(main_redis):
    ticket = stream.issue_ticket({"user_id": 1, "tenant_id": 1, "camera_id": 2, "purpose": "live"})
    assert stream.redeem_ticket(ticket, 2, "live")["user_id"] == 1
    with pytest.raises(stream.TicketError) as excinfo:
        stream.redeem_ticket(ticket, 2, "live")
    assert excinfo.value.status_code == 401


def test_live_ticket_presented_for_wrong_purpose_or_camera_is_burned(main_redis):
    ticket = stream.issue_ticket({"user_id": 1, "tenant_id": 1, "camera_id": 2, "purpose": "stream"})
    with pytest.raises(stream.TicketError) as excinfo:
        stream.redeem_ticket(ticket, 2, "live")
    assert excinfo.value.status_code == 403
    live = stream.issue_ticket({"user_id": 1, "tenant_id": 1, "camera_id": 2, "purpose": "live"})
    with pytest.raises(stream.TicketError) as excinfo:
        stream.redeem_ticket(live, 3, "live")
    assert excinfo.value.status_code == 403
    with pytest.raises(stream.TicketError):
        stream.redeem_ticket(live, 2, "live")  # already consumed


def test_setup_tickets_survive_reuse_within_ttl(main_redis):
    ticket = stream.issue_ticket({"user_id": 1, "tenant_id": 1, "camera_id": 2, "purpose": "preview"})
    assert stream.redeem_ticket(ticket, 2, "preview")["tenant_id"] == 1
    assert stream.redeem_ticket(ticket, 2, "preview")["tenant_id"] == 1
    assert 0 < main_redis.ttl(f"{stream.TICKET_PREFIX}{ticket}") <= stream.TICKET_TTL


def test_redis_down_refuses_live_and_uses_expiring_memory_for_setup(monkeypatch):
    monkeypatch.setattr(stream, "ticket_redis", lambda: _Down())
    stream.local_tickets.clear()
    with pytest.raises(stream.TicketError) as excinfo:
        stream.issue_ticket({"user_id": 1, "tenant_id": 1, "camera_id": 2, "purpose": "live"})
    assert excinfo.value.status_code == 503
    assert len(stream.local_tickets) == 0
    with pytest.raises(stream.TicketError) as excinfo:
        stream.redeem_ticket("x" * 43, 2, "live")
    assert excinfo.value.status_code == 503

    ticket = stream.issue_ticket({"user_id": 1, "tenant_id": 1, "camera_id": 2, "purpose": "preview"})
    assert stream.redeem_ticket(ticket, 2, "preview")["camera_id"] == 2
    # The fallback entry expires with the same TTL.
    now = time.monotonic()
    monkeypatch.setattr(stream.time, "monotonic", lambda: now + stream.TICKET_TTL + 1)
    with pytest.raises(stream.TicketError):
        stream.redeem_ticket(ticket, 2, "preview")


def test_memory_fallback_is_bounded():
    store = stream._LocalTicketStore(limit=3)
    for index in range(10):
        store.put(f"k{index}", "v", 60)
    assert len(store) <= 3
    assert store.get("k9") == "v"


@pytest.mark.asyncio
async def test_ticket_api_records_live_binding_claims(authed_client, main_redis):
    res = await authed_client.post("/api/stream/ticket", json={"camera_id": 1, "purpose": "live"})
    assert res.status_code == 200
    ticket = res.json()["ticket"]
    import json

    payload = json.loads(main_redis.get(f"{stream.TICKET_PREFIX}{ticket}"))
    assert payload["purpose"] == "live" and payload["role"] == "owner"
    assert payload["token_version"] == 1 and isinstance(payload["exp"], int)
    assert payload["exp"] > time.time()


@pytest.mark.asyncio
async def test_ticket_api_hides_other_tenants_cameras(authed_client, main_redis):
    res = await authed_client.post("/api/stream/ticket", json={"camera_id": 999, "purpose": "live"})
    assert res.status_code == 404


@pytest.mark.asyncio
async def test_stream_config_describes_the_websocket_live_view(authed_client):
    res = await authed_client.get("/api/stream/config")
    assert res.status_code == 200
    body = res.json()
    assert body["live_transport"] == "websocket"
    assert body["max_viewers_per_camera"] == 4
    assert not any("webrtc" in key for key in body)


@pytest.mark.asyncio
async def test_whep_endpoint_is_gone(authed_client):
    res = await authed_client.post("/api/stream/1/whep?ticket=" + "x" * 40, content="v=0")
    assert res.status_code in {404, 405}


# ── previews read redis-transient only ────────────────────────────────────


@pytest.mark.asyncio
async def test_preview_reads_the_still_from_redis_transient(authed_client, main_redis, transient):
    transient.set(transient_redis.legacy_frame_key(1), b"\xff\xd8jpeg", ex=5)
    main_redis.set("sentinel:frame:1", b"stale-main-redis-frame")
    res = await authed_client.post("/api/stream/ticket", json={"camera_id": 1, "purpose": "preview"})
    ticket = res.json()["ticket"]
    res = await authed_client.get(f"/api/stream/1/preview?ticket={ticket}")
    assert res.status_code == 200
    assert res.content == b"\xff\xd8jpeg"
    assert res.headers["content-type"] == "image/jpeg"


@pytest.mark.asyncio
async def test_preview_is_unavailable_without_a_still(authed_client, main_redis, transient):
    res = await authed_client.post("/api/stream/ticket", json={"camera_id": 1, "purpose": "preview"})
    res = await authed_client.get(f"/api/stream/1/preview?ticket={res.json()['ticket']}")
    assert res.status_code == 503


@pytest.mark.asyncio
async def test_mjpeg_generator_keeps_the_preview_demand_alive(transient, db_engine):
    engine, tenant, camera = db_engine
    transient.set(transient_redis.legacy_frame_key(camera.id), b"\xff\xd8a", ex=5)
    generator = stream._mjpeg_generator(
        camera.id,
        ticket_payload={"tenant_id": tenant.id, "user_id": 1, "role": "owner", "token_version": 1},
        db_bind=engine,
    )
    part = await generator.__anext__()
    assert b"Content-Type: image/jpeg" in part and part.rstrip().endswith(b"\xff\xd8a")
    assert transient.ttl(transient_redis.legacy_frame_demand_key(camera.id)) > 0
    await generator.aclose()


# ── configuration ─────────────────────────────────────────────────────────


def test_transient_url_password_is_injected_from_file(tmp_path):
    secret = tmp_path / "redis-transient.password"
    secret.write_text("s3cr+t/pw\n")
    config = RedisConfig(transient_url="redis://redis-transient:6379/0", transient_password_file=str(secret))
    assert config.transient_url == "redis://:s3cr%2Bt%2Fpw@redis-transient:6379/0"
    assert config.url == "redis://127.0.0.1:6379/0"  # main untouched without a file
    missing = RedisConfig(transient_password_file=str(tmp_path / "missing"))
    assert missing.transient_url == "redis://127.0.0.1:6380/0"
    again = RedisConfig(**config.model_dump())
    assert again.transient_url == config.transient_url  # idempotent


def test_transient_url_env_override(monkeypatch):
    monkeypatch.setenv("SENTINEL_REDIS__TRANSIENT_URL", "redis://example:6390/1")
    assert SentinelConfig().redis.transient_url == "redis://example:6390/1"


def test_transient_helpers_use_the_transient_url(monkeypatch):
    config = SentinelConfig()
    config.redis.transient_url = "redis://transient-host:6399/0"
    client = transient_redis.get_transient_redis(config)
    kwargs = client.connection_pool.connection_kwargs
    assert kwargs["host"] == "transient-host" and kwargs["port"] == 6399
    assert kwargs["socket_connect_timeout"] == transient_redis.CONNECT_TIMEOUT_S
    async_client = transient_redis.get_transient_redis_async(config)
    assert async_client.connection_pool.connection_kwargs["host"] == "transient-host"
    assert transient_redis.live_video_channel(3) == "sentinel:live:3:v"
    assert transient_redis.live_video_channel(3, 2) == "sentinel:live:3:v:2"
    assert transient_redis.live_meta_channel(3) == "sentinel:live:3:m"
    assert transient_redis.live_demand_key(3) == "sentinel:live:3:demand"


def test_streaming_config_has_no_webrtc_keys():
    fields = SentinelConfig().streaming.model_dump()
    assert not any("webrtc" in key for key in fields)
    assert fields["live_max_viewers_per_camera"] == 4
    assert fields["live_max_viewers_per_process"] == 12
    assert fields["live_max_sockets_per_user"] == 6
    assert fields["live_session_max_hours"] == 12


def test_compose_runs_a_hardened_non_persistent_transient_redis():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    services = compose["services"]
    transient = services["redis-transient"]
    assert transient["image"] == services["redis"]["image"]  # same pinned digest
    assert "@sha256:" in transient["image"]
    command = " ".join(transient["entrypoint"])
    for flag in (
        "--appendonly no", '--save ""', "--maxmemory 64mb", "--maxmemory-policy allkeys-lru",
        '--client-output-buffer-limit "pubsub 8mb 2mb 10"', "requirepass",
    ):
        assert flag in command
    assert "redis-transient.password" in command and "--requirepass" not in command
    assert transient["read_only"] is True
    assert transient["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in transient["security_opt"]
    assert transient["mem_limit"] == "96m"
    assert "healthcheck" in transient and "REDISCLI_AUTH" in str(transient["healthcheck"]["test"])
    assert transient["networks"] == ["transient"]
    assert compose["networks"]["transient"]["internal"] is True
    assert "volumes" not in transient or all(v.get("read_only") for v in transient["volumes"])
    for name in ("api", "inference", "worker"):
        assert "redis-transient" not in (services[name].get("depends_on") or {})  # optional
        assert "transient" in services[name]["networks"]
    env = services["api"]["environment"]
    assert env["SENTINEL_REDIS__TRANSIENT_URL"] == "redis://redis-transient:6379/0"
    assert env["SENTINEL_REDIS__TRANSIENT_PASSWORD_FILE"].endswith("redis-transient.password")
    init = " ".join(services["data-init"]["entrypoint"])
    assert "redis-secrets" in init and "chmod 0440" in init


def test_nginx_forwards_host_and_origin_for_live_sockets():
    conf = (ROOT / "nginx" / "sentinel.conf").read_text()
    ws_block = conf[conf.index("location /ws/"):]
    ws_block = ws_block[: ws_block.index("}")]
    assert "proxy_set_header Host $http_host" in ws_block
    assert "Upgrade" in ws_block


# ── revocation notifications ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_orm_changes_notify_revocation_subscribers(db_engine, monkeypatch):
    from sqlalchemy import select

    from sentinel.models.base import get_session
    from sentinel.models.user import User

    monkeypatch.setattr(session_revocation, "_publish_remote", lambda _ids: None)
    session_revocation.install()
    seen: list[set[int]] = []
    unsubscribe = session_revocation.subscribe(seen.append)
    engine, _tenant, _camera = db_engine
    try:
        async for session in get_session(engine):
            user = (await session.execute(select(User))).scalars().first()
            user.email = "renamed@test.com"  # not security relevant
            await session.commit()
            assert seen == []
            user.token_version += 1
            await session.commit()
            assert seen == [{user.id}]
            user.role = "viewer"
            await session.rollback()  # rolled back changes notify nobody
            assert len(seen) == 1
            break
    finally:
        unsubscribe()


def test_remote_revocation_messages_are_validated():
    assert session_revocation.parse_remote(b"[1, 2]") == {1, 2}
    assert session_revocation.parse_remote(b'{"a": 1}') == set()
    assert session_revocation.parse_remote(b"[true, \"x\", 3]") == {3}
    assert session_revocation.parse_remote(b"garbage") == set()


# ── metrics ───────────────────────────────────────────────────────────────


def test_reader_stats_become_prometheus_gauges():
    from sentinel.metrics.exporter import global_metrics_registry

    live_metrics.apply_reader_stats(
        {"encode_budget_fps": 60, "encode_active_variants": 2,
         "cameras": {"3": {"connected": True, "reader_fps": 14.9, "reader_drops": 7, "encode_ms": 4.2,
                           "encoded_frames": 100, "publish_failures": 0, "last_frame_age_s": 0.05}}}
    )
    text = global_metrics_registry.generate_prometheus_text()
    assert 'sentinel_live_reader_fps{camera="3"} 14.9' in text
    assert 'sentinel_live_reader_drops_total{camera="3"} 7.0' in text
    assert "sentinel_live_encode_budget_fps 60.0" in text


@pytest.mark.asyncio
async def test_metrics_report_transient_down_without_failing(monkeypatch):
    from sentinel.metrics.exporter import global_metrics_registry

    class _Broken:
        async def info(self, *_a):
            raise redis_lib.ConnectionError("down")

        async def aclose(self):
            return None

    monkeypatch.setattr(live_metrics, "get_transient_redis_async", lambda **_k: _Broken())
    await live_metrics.sample_live_metrics()
    assert "sentinel_transient_redis_up 0.0" in global_metrics_registry.generate_prometheus_text()


@pytest.mark.asyncio
async def test_trace_api_applies_identity_policy(authed_client, monkeypatch):
    from sentinel.api import inference_trace
    from sentinel.inference.trace import InferenceTrace

    server = fakeredis.FakeServer()
    monkeypatch.setattr(
        inference_trace.redis_lib.Redis, "from_url",
        staticmethod(lambda *_a, **_k: fakeredis.FakeRedis(server=server)),
    )

    async def resolver(_tenant, ids, session=None):
        return {i: "Visitor 4" for i in ids}

    monkeypatch.setattr("sentinel.services.live_identity.resolve_identity_names", resolver)
    InferenceTrace(fakeredis.FakeRedis(server=server), 1).emit(
        "face", "track #3 recognised as {identity}", identity_id=12, st="known", track=3
    )
    guard = (await authed_client.get("/api/inference/trace/1")).json()["entries"][0]
    assert guard["message"] == "track #3 recognised as Known"
    assert "identity_id" not in guard["data"]
    analyst = (await authed_client.get("/api/inference/trace/1", params={"mode": "analyst"})).json()["entries"][0]
    assert analyst["message"] == "track #3 recognised as Visitor 4"
