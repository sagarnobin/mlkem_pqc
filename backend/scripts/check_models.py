"""Check that every model matches its real Supabase table (columns exist, types readable).

Run from the backend folder:  poetry run python scripts/check_models.py
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import func, select  # noqa: E402

from app.db import models  # noqa: E402
from app.db.session import dispose_engine, get_engine  # noqa: E402

MODELS = [
    models.Device,
    models.Reading,
    models.Session,
    models.HandshakeEvent,
    models.MigrationEvent,
    models.FallbackEvent,
    models.KeyRenewal,
    models.GatewayPolicy,
]


async def main() -> int:
    failed = 0
    try:
        async with get_engine().connect() as conn:
            for model in MODELS:
                name = model.__tablename__
                try:
                    await conn.execute(select(model).limit(1))  # every mapped column must exist
                    count = (await conn.execute(select(func.count()).select_from(model))).scalar_one()
                    print(f"OK    {name:<18} {count} rows")
                except Exception as exc:
                    failed += 1
                    await conn.rollback()
                    print(f"FAIL  {name:<18} {type(exc).__name__}: {str(exc).splitlines()[0]}")
    finally:
        await dispose_engine()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))