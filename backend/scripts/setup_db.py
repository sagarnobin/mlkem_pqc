"""Create or update the database schema by applying backend/migrations/*.sql in name order.

Run from the backend folder:  poetry run python scripts/setup_db.py
Options:
  --status   list migrations and whether each has been applied, change nothing

Each file runs in its own transaction and is recorded in schema_migrations, so running
this again only applies files added since. Name new files YYYYMMDD_description.sql.
"""
import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db.session import db_configured, dispose_engine, get_engine  # noqa: E402

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"

TRACKING_TABLE = """
create table if not exists schema_migrations (
    filename   text primary key,
    applied_at timestamptz not null default now()
);
alter table schema_migrations enable row level security;
"""


def migration_files() -> list[Path]:
    return sorted(MIGRATIONS_DIR.glob("*.sql"))


async def main(status_only: bool) -> int:
    if not db_configured():
        print("FAIL  DATABASE_URL is empty. Fill it in backend/.env first.")
        return 1

    files = migration_files()
    if not files:
        print(f"No .sql files in {MIGRATIONS_DIR}")
        return 0

    try:
        async with get_engine().connect() as conn:
            # asyncpg runs a multi-statement script only through its plain execute(),
            # so use the driver connection directly.
            raw = (await conn.get_raw_connection()).driver_connection
            await raw.execute(TRACKING_TABLE)
            applied = {r["filename"] for r in await raw.fetch("select filename from schema_migrations")}

            pending = [f for f in files if f.name not in applied]
            for f in files:
                state = "applied" if f.name in applied else "pending"
                print(f"{state:8}  {f.name}")

            if status_only:
                return 0
            if not pending:
                print("\nDatabase is up to date.")
                return 0

            print()
            for f in pending:
                async with raw.transaction():
                    await raw.execute(f.read_text(encoding="utf-8"))
                    await raw.execute("insert into schema_migrations (filename) values ($1)", f.name)
                print(f"OK    applied {f.name}")
    except Exception as exc:  # report the cause, never the connection string
        print(f"FAIL  {type(exc).__name__}: {exc}")
        return 1
    finally:
        await dispose_engine()

    print("\nDone. Check with:  python scripts/check_db.py")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--status", action="store_true", help="show applied and pending migrations only")
    args = parser.parse_args()
    sys.exit(asyncio.run(main(args.status)))
