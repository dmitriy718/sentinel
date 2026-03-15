"""Initialize the database — create tables and default admin tenant/user.

Usage:
    python scripts/init_db.py <admin_password>

The admin password must meet security requirements:
- At least 12 characters
- At least 1 uppercase letter
- At least 1 number
- At least 1 symbol
"""

import asyncio
import re
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from sentinel.config import load_config
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.utils.security import hash_password


def validate_password(password: str) -> bool:
    """Validate password meets security requirements."""
    if len(password) < 12:
        return False
    if not any(c.isupper() for c in password):
        return False
    if not any(c.isdigit() for c in password):
        return False
    if not re.search(r'[!@#$%^&*()_+\-=\[\]{};\':"\\|,.<>\/?]', password):
        return False
    return True


def generate_secure_password() -> str:
    """Generate a random password that meets all requirements."""
    chars = "abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    symbols = "!@#$%&*-_=+"
    password = [
        secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ"),
        secrets.choice("23456789"),
        secrets.choice(symbols),
    ]
    password += [secrets.choice(chars) for _ in range(13)]
    # Shuffle to avoid predictable positions
    result = list(password)
    secrets.SystemRandom().shuffle(result)
    return "".join(result)


async def init_db(admin_password: str) -> None:
    config = load_config()
    engine = get_engine(config.database.url)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async for session in get_session(engine):
        from sqlalchemy import select

        result = await session.execute(select(Tenant).where(Tenant.slug == "system"))
        if result.scalar_one_or_none() is None:
            tenant = Tenant(name="System Admin", slug="system", subscription_tier="admin")
            session.add(tenant)
            await session.flush()

            admin = User(
                tenant_id=tenant.id,
                email="admin@sentinel.local",
                password_hash=hash_password(admin_password),
                role="admin",
            )
            session.add(admin)
            await session.commit()
            print(f"Created admin tenant (id={tenant.id}) and user (admin@sentinel.local)")
            print(f"Admin password: {admin_password}")
            print("IMPORTANT: Save this password securely. It cannot be recovered.")
        else:
            print("Database already initialized.")

    await engine.dispose()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        password = sys.argv[1]
        if not validate_password(password):
            print("ERROR: Password must be at least 12 characters with 1 uppercase, 1 number, and 1 symbol.")
            sys.exit(1)
    else:
        password = generate_secure_password()
        print(f"No password provided. Generated secure password.")

    asyncio.run(init_db(password))
