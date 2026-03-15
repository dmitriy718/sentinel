"""Shared test fixtures — reset global state between tests."""

import pytest
import sentinel.api.deps as deps
import sentinel.api.auth as auth_mod


@pytest.fixture(autouse=True)
def reset_global_state():
    """Reset cached state between tests to prevent cross-contamination."""
    deps._engine = None
    deps._jwt_secret_cache = None
    auth_mod._login_attempts.clear()
    yield
    deps._engine = None
    deps._jwt_secret_cache = None
    auth_mod._login_attempts.clear()
