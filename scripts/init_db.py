"""Create an initial tenant and administrator without exposing credentials.

Interactive:
    python scripts/init_db.py

Automation (the password is read from standard input, never argv):
    printf '%s' "$PASSWORD" | python scripts/init_db.py --password-stdin
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import re
import sys
from pathlib import Path

from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).parent.parent))

from sentinel.config import load_config
from sentinel.migrations import run_migrations
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.utils.passwords import validate_password_policy
from sentinel.utils.security import hash_password
import sentinel.models  # noqa: F401 -- register every table before create_all

_TIERS = {"admin", "basic", "standard", "premium"}
_SLUG = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?")
_EMAIL = re.compile(r"[^@\s]{1,64}@[^@\s]{1,189}")


def validate_password(password: str) -> bool:
    """Return whether a bootstrap password meets the enforced policy."""
    return validate_password_policy(password).valid


def _validate_identity(
    *,
    email: str,
    tenant_name: str,
    tenant_slug: str,
    tier: str,
) -> None:
    if not _EMAIL.fullmatch(email) or len(email) > 254:
        raise ValueError("Administrator email is invalid")
    if not 1 <= len(tenant_name.strip()) <= 100:
        raise ValueError("Tenant name must contain 1 to 100 characters")
    if not _SLUG.fullmatch(tenant_slug):
        raise ValueError("Tenant slug must be lowercase letters, digits, and hyphens")
    if tier not in _TIERS:
        raise ValueError(f"Tier must be one of: {', '.join(sorted(_TIERS))}")


async def init_db(
    admin_password: str,
    *,
    email: str = "admin@sentinel.com",
    tenant_name: str = "System Admin",
    tenant_slug: str = "system",
    tier: str = "admin",
    role: str = "admin",
    platform_admin: bool = True,
) -> bool:
    """Create missing bootstrap records and return whether a user was created."""
    email = email.strip().lower()
    tenant_name = tenant_name.strip()
    tenant_slug = tenant_slug.strip().lower()
    tier = tier.strip().lower()
    role = role.strip().lower()
    if role not in {"owner", "admin"}:
        raise ValueError("Bootstrap user role must be 'owner' or 'admin'")
    if role == "owner" and platform_admin:
        raise ValueError("Platform administrators cannot be tenant owners (use --tenant-admin)")
    _validate_identity(
        email=email,
        tenant_name=tenant_name,
        tenant_slug=tenant_slug,
        tier=tier,
    )
    if not validate_password(admin_password):
        raise ValueError(
            "Password must be 12-72 UTF-8 bytes with uppercase, lowercase, "
            "number, supported symbol, and no whitespace"
        )

    config = load_config()
    engine = get_engine(config.database.url)
    created = False
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        await run_migrations(engine)

        async for session in get_session(engine):
            async with session.begin():
                tenant = (
                    await session.execute(
                        select(Tenant).where(Tenant.slug == tenant_slug)
                    )
                ).scalar_one_or_none()
                if tenant is None:
                    tenant = Tenant(
                        name=tenant_name,
                        slug=tenant_slug,
                        subscription_tier=tier,
                    )
                    session.add(tenant)
                    await session.flush()

                user = (
                    await session.execute(
                        select(User).where(User.email == email)
                    )
                ).scalar_one_or_none()
                if user is not None and user.tenant_id != tenant.id:
                    raise ValueError(
                        "Administrator email already belongs to another tenant"
                    )
                if user is None:
                    session.add(
                        User(
                            tenant_id=tenant.id,
                            email=email,
                            password_hash=hash_password(admin_password),
                            role=role,
                            is_platform_admin=platform_admin,
                            password_change_required=True,
                        )
                    )
                    created = True
            break
    finally:
        await engine.dispose()
    return created


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--password-stdin", action="store_true")
    parser.add_argument("--email", default="admin@sentinel.com")
    parser.add_argument("--tenant-name", default="System Admin")
    parser.add_argument("--tenant-slug", default="system")
    parser.add_argument("--tier", choices=sorted(_TIERS), default="admin")
    parser.add_argument("--role", choices=("owner", "admin"), default="admin")
    parser.add_argument(
        "--tenant-admin",
        action="store_true",
        help="Create a tenant user (admin or owner), not a fleet platform administrator",
    )
    return parser


def main() -> int:
    args = _parser().parse_args()
    if args.password_stdin:
        password = sys.stdin.read(1024).rstrip("\r\n")
    elif sys.stdin.isatty():
        password = getpass.getpass("Bootstrap administrator password: ")
    else:
        print(
            "ERROR: use --password-stdin for non-interactive provisioning",
            file=sys.stderr,
        )
        return 2

    try:
        created = asyncio.run(
            init_db(
                password,
                email=args.email,
                tenant_name=args.tenant_name,
                tenant_slug=args.tenant_slug,
                tier=args.tier,
                role=args.role,
                platform_admin=not args.tenant_admin,
            )
        )
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(
        "Bootstrap administrator created."
        if created
        else "Bootstrap records already exist; password was not changed."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
