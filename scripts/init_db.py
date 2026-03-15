"""Initialize the database — create tables and default admin tenant/user."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from sentinel.config import load_config
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.utils.security import hash_password


async def init_db() -> None:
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
                password_hash=hash_password("changeme"),
                role="admin",
            )
            session.add(admin)
            await session.commit()
            print(f"Created admin tenant (id={tenant.id}) and user (admin@sentinel.local)")
        else:
            print("Database already initialized.")

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(init_db())
