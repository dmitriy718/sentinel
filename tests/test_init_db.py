"""Bootstrap provisioning regression tests."""

from __future__ import annotations

from sqlalchemy import select

from scripts.init_db import init_db, validate_password
from sentinel.models.base import get_engine, get_session
from sentinel.models.user import User
from sentinel.utils.security import verify_password


def test_validate_password_enforces_bootstrap_policy():
    assert validate_password("Strong-Edge9!")
    assert not validate_password("admin")
    assert not validate_password("NoSymbol12345")
    assert not validate_password("NoNumberHere!")
    assert not validate_password("has whitespace 9A!")
    assert not validate_password("A9!" + ("x" * 70))


async def test_init_db_is_idempotent_and_does_not_reset_password(
    tmp_path,
    monkeypatch,
):
    database_path = tmp_path / "bootstrap.db"
    database_url = f"sqlite+aiosqlite:///{database_path.as_posix()}"
    monkeypatch.setenv("SENTINEL_DATABASE__URL", database_url)
    monkeypatch.setenv("SENTINEL_CONFIG_PATH", str(tmp_path / "missing.yaml"))

    assert await init_db("Original-Edge9!")
    assert not await init_db("Different-Edge8!")

    engine = get_engine(database_url)
    try:
        async for session in get_session(engine):
            user = (
                await session.execute(
                    select(User).where(User.email == "admin@sentinel.com")
                )
            ).scalar_one()
            assert verify_password("Original-Edge9!", user.password_hash)
            assert not verify_password("Different-Edge8!", user.password_hash)
            assert user.is_platform_admin
            assert user.password_change_required
            break
    finally:
        await engine.dispose()
