"""Tests for database engine and session setup."""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.models.base import get_engine, get_session


@pytest.mark.asyncio
async def test_get_engine_returns_async_engine():
    engine = get_engine("sqlite+aiosqlite:///")
    assert engine is not None
    await engine.dispose()


@pytest.mark.asyncio
async def test_get_session_yields_async_session():
    engine = get_engine("sqlite+aiosqlite:///")
    async for session in get_session(engine):
        assert isinstance(session, AsyncSession)
    await engine.dispose()
