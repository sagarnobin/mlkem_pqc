"""Fill the database with dummy data for testing. Safe to run again (it updates, never duplicates).

Run from the backend folder:  poetry run python scripts/seed_dummy.py
This file grows as we add endpoints. Real data from the gateway and edge replaces it later.
"""
import asyncio
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy.dialects.postgresql import insert  # noqa: E402

from app.db.enums import CryptoMode, DeviceStatus  # noqa: E402
from app.db.models import Device, Reading  # noqa: E402
from app.db.session import dispose_engine, get_engine  # noqa: E402

# (status, mode) for METER-001 .. METER-015: a mix so the dashboard has something to show
DEVICE_STATES = [
    (DeviceStatus.online, CryptoMode.pq_only),     # 001
    (DeviceStatus.online, CryptoMode.pq_only),     # 002
    (DeviceStatus.online, CryptoMode.pq_only),     # 003
    (DeviceStatus.online, CryptoMode.hybrid),      # 004
    (DeviceStatus.online, CryptoMode.hybrid),      # 005
    (DeviceStatus.online, CryptoMode.hybrid),      # 006
    (DeviceStatus.online, CryptoMode.hybrid),      # 007
    (DeviceStatus.migrating, CryptoMode.hybrid),   # 008
    (DeviceStatus.online, CryptoMode.classical),   # 009
    (DeviceStatus.online, CryptoMode.classical),   # 010
    (DeviceStatus.offline, CryptoMode.hybrid),     # 011
    (DeviceStatus.migrating, CryptoMode.classical),  # 012
    (DeviceStatus.online, CryptoMode.classical),   # 013
    (DeviceStatus.online, CryptoMode.classical),   # 014
    (DeviceStatus.online, CryptoMode.classical),   # 015
]


async def seed_devices(conn) -> None:
    now = datetime.now(timezone.utc)
    rows = [
        {
            "device_id": f"METER-{i:03d}",
            "display_name": chr(ord("A") + i - 1),  # A to O
            "firmware_version": "1.4.2",
            "status": status,
            "current_mode": mode,
            "updated_at": now,
        }
        for i, (status, mode) in enumerate(DEVICE_STATES, start=1)
    ]
    stmt = insert(Device).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=[Device.device_id],
        set_={
            "display_name": stmt.excluded.display_name,
            "firmware_version": stmt.excluded.firmware_version,
            "status": stmt.excluded.status,
            "current_mode": stmt.excluded.current_mode,
            "updated_at": stmt.excluded.updated_at,
        },
    )
    await conn.execute(stmt)
    print(f"OK    devices            {len(rows)} rows upserted")


READING_MINUTES = 10  # how much history to generate, ending now
CHUNK = 2000  # rows per INSERT, keeps each statement under the database parameter limit


async def seed_readings(conn) -> None:
    """One reading per meter per second for the last few minutes, with two realistic gaps."""
    rng = random.Random(42)
    end = datetime.now(timezone.utc).replace(microsecond=0)
    seconds = READING_MINUTES * 60
    rows = []
    for meter in range(1, 16):
        sensor_id = f"METER-{meter:03d}"
        for back in range(seconds):  # back = seconds before now
            if sensor_id == "METER-011" and back < 120:
                continue  # offline meter: no readings for the last 2 minutes
            rows.append(
                {
                    "sensor_id": sensor_id,
                    "timestamp": end - timedelta(seconds=back),
                    "value": round(rng.uniform(200, 300), 1),
                    # METER-008 caught up after a short outage: 20 buffered readings sent late
                    "delayed": sensor_id == "METER-008" and 100 <= back < 120,
                }
            )
    for i in range(0, len(rows), CHUNK):
        stmt = insert(Reading).values(rows[i : i + CHUNK]).on_conflict_do_nothing()
        await conn.execute(stmt)
    print(f"OK    readings           {len(rows)} rows generated (existing seconds are skipped)")


async def main() -> None:
    try:
        async with get_engine().begin() as conn:  # one transaction: all or nothing
            await seed_devices(conn)
            await seed_readings(conn)
    finally:
        await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())