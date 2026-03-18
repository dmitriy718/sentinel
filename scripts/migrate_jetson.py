"""Add missing columns to existing Jetson database tables."""
import asyncio
import sqlalchemy as sa
from sentinel.config import load_config
from sentinel.models.base import get_engine


async def migrate():
    config = load_config()
    engine = get_engine(config.database.url)
    async with engine.begin() as conn:
        alters = [
            "ALTER TABLE cameras ADD COLUMN deleted_at DATETIME",
            "ALTER TABLE alert_notifications ADD COLUMN delivery_status VARCHAR(20) DEFAULT 'pending'",
            "ALTER TABLE alert_notifications ADD COLUMN retry_count INTEGER DEFAULT 0",
            "ALTER TABLE alert_notifications ADD COLUMN last_error VARCHAR(2000)",
        ]
        for sql in alters:
            try:
                await conn.execute(sa.text(sql))
                print(f"OK: {sql}")
            except Exception as e:
                print(f"SKIP ({e})")
    await engine.dispose()
    print("Migration complete")


asyncio.run(migrate())
