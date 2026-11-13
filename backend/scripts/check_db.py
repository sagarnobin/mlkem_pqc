"""Terminal check: can we reach Supabase, and do the 8 expected tables exist?

Run from the backend folder:  python scripts/check_db.py
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text  # noqa: E402

from app.db.session import db_configured, dispose_engine, get_engine  # noqa: E402

EXPECTED = [
    "devices",
    "readings",
    "sessions",
    "handshake_events",
    "migration_events",
    "fallback_events",
    "key_renewals",
    "gateway_policy",
]


async def main() -> int:
    if not db_configured():
        print("FAIL  DATABASE_URL is empty. Fill it in backend/.env first.")
        return 1
    try:
        async with get_engine().connect() as conn:
            version = (await conn.execute(text("select version()"))).scalar_one()
            print(f"OK    connected: {version.split(',')[0]}")
            rows = await conn.execute(
                text("select table_name from information_schema.tables where table_schema = 'public'")
            )
            found = {r[0] for r in rows}
            missing = [t for t in EXPECTED if t not in found]
            for t in EXPECTED:
                if t in found:
                    count = (await conn.execute(text(f'select count(*) from "{t}"'))).scalar_one()
                    print(f"OK    {t:<18} {count} rows")
                else:
                    print(f"FAIL  {t:<18} table not found")
            return 1 if missing else 0
    except Exception as exc:
        print(f"FAIL  could not connect: {type(exc).__name__}: {exc}")
        print("      Check the password, the pooler host and port, and URL-encoding of special characters.")
        return 1
    finally:
        await dispose_engine()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
