"""Print the real database structure (columns, enums, constraints, indexes).

Run from the backend folder:  poetry run python scripts/dump_schema.py
Paste the output back so the API models match the database exactly.
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text  # noqa: E402

from app.db.session import dispose_engine, get_engine  # noqa: E402

COLUMNS = """
select table_name, column_name, udt_name, is_nullable, column_default
from information_schema.columns
where table_schema = 'public'
order by table_name, ordinal_position
"""

ENUMS = """
select t.typname, string_agg(e.enumlabel, ', ' order by e.enumsortorder)
from pg_type t
join pg_enum e on e.enumtypid = t.oid
join pg_namespace n on n.oid = t.typnamespace
where n.nspname = 'public'
group by t.typname
order by t.typname
"""

CONSTRAINTS = """
select conrelid::regclass::text, conname, pg_get_constraintdef(oid)
from pg_constraint
where connamespace = 'public'::regnamespace and contype in ('p', 'f', 'u', 'c')
order by 1, 2
"""

INDEXES = """
select tablename, indexdef
from pg_indexes
where schemaname = 'public'
order by 1, 2
"""


async def main() -> None:
    try:
        async with get_engine().connect() as conn:
            print("== COLUMNS (table | column | type | nullable | default)")
            current = None
            for table, col, udt, nullable, default in await conn.execute(text(COLUMNS)):
                if table != current:
                    print(f"\n[{table}]")
                    current = table
                null = "null" if nullable == "YES" else "not null"
                print(f"  {col} | {udt} | {null} | {default or ''}")

            print("\n== ENUMS")
            for name, labels in await conn.execute(text(ENUMS)):
                print(f"  {name}: {labels}")

            print("\n== CONSTRAINTS")
            for table, name, definition in await conn.execute(text(CONSTRAINTS)):
                print(f"  {table} | {name} | {definition}")

            print("\n== INDEXES")
            for table, definition in await conn.execute(text(INDEXES)):
                print(f"  {table} | {definition}")
    finally:
        await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())