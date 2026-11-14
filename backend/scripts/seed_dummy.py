"""Fill the database with dummy data for testing. Safe to run again (it updates, never duplicates).

Run from the backend folder:  poetry run python scripts/seed_dummy.py
This file grows as we add endpoints. Real data from the gateway and edge replaces it later.
"""
import asyncio
import random
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy.dialects.postgresql import insert  # noqa: E402

from app.db.enums import CryptoMode, DeviceStatus, FallbackType  # noqa: E402
from app.db.models import (  # noqa: E402
    Device,
    FallbackEvent,
    HandshakeEvent,
    MigrationEvent,
    Reading,
    Session,
)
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


# ---------------------------------------------------------------------------
# Sessions and events. IDs are generated from fixed names, so running the script again
# refreshes the same rows instead of adding duplicates (and resets alerts to unacknowledged).
# ---------------------------------------------------------------------------

LADDER = [CryptoMode.classical, CryptoMode.hybrid, CryptoMode.pq_only]
STARTED_AGO = {  # when a meter's session in each mode started, relative to now
    CryptoMode.classical: timedelta(hours=3),
    CryptoMode.hybrid: timedelta(hours=2),
    CryptoMode.pq_only: timedelta(minutes=100),
}
OFFERED = {  # modes a device offers in a handshake for each mode
    CryptoMode.classical: ["classical"],
    CryptoMode.hybrid: ["classical", "hybrid"],
    CryptoMode.pq_only: ["classical", "hybrid", "pq_only"],
}


def seed_id(*parts: str) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_URL, "pqc-seed/" + "/".join(parts))


async def upsert(conn, model, rows: list[dict], key: str) -> None:
    """Insert rows; if the key exists already, overwrite every other column."""
    stmt = insert(model).values(rows)
    update = {c.name: stmt.excluded[c.name] for c in model.__table__.columns if c.name != key}
    await conn.execute(stmt.on_conflict_do_update(index_elements=[key], set_=update))


async def seed_sessions_and_events(conn) -> None:
    now = datetime.now(timezone.utc)
    sessions, handshakes, migrations, fallbacks = [], [], [], []
    current_session: dict[str, uuid.UUID] = {}

    def add_session(name, a, b, mode, start, end=None, end_reason=None, device=None):
        sid = seed_id("session", name)
        sessions.append(
            {"session_id": sid, "participant_a": a, "participant_b": b, "mode": mode,
             "started_at": start, "ended_at": end, "end_reason": end_reason}
        )
        handshakes.append(
            {"event_id": seed_id("handshake", name), "session_id": sid, "device_id": device,
             "modes_offered": OFFERED[mode], "mode_agreed": mode, "success": True,
             "failure_reason": None, "occurred_at": start}
        )
        return sid

    # Each meter walks up the ladder classical -> hybrid -> pq_only until its current mode.
    for i, (status, mode) in enumerate(DEVICE_STATES, start=1):
        meter = f"METER-{i:03d}"
        steps = LADDER[: LADDER.index(mode) + 1]
        for k, step in enumerate(steps):
            last = k == len(steps) - 1
            start = now - STARTED_AGO[step]
            if not last:
                end, reason = now - STARTED_AGO[steps[k + 1]], "migration"
            elif status == DeviceStatus.offline:
                end, reason = now - timedelta(minutes=2), "link_down"
            else:
                end, reason = None, None
            sid = add_session(f"{meter}/{step.value}", meter, "GATEWAY", step, start, end, reason, meter)
            if last:
                current_session[meter] = sid
            if k > 0:
                migrations.append(
                    {"event_id": seed_id("migration", meter, step.value), "device_id": meter,
                     "from_mode": steps[k - 1], "to_mode": step, "success": True,
                     "failure_reason": None, "occurred_at": start}
                )

    # Gateway to FastAPI: classical first, upgraded to hybrid.
    add_session("gateway/classical", "GATEWAY", "FASTAPI", CryptoMode.classical,
                now - timedelta(hours=6), now - timedelta(hours=5), "migration")
    add_session("gateway/hybrid", "GATEWAY", "FASTAPI", CryptoMode.hybrid, now - timedelta(hours=5))

    def failed_handshake(meter, minutes_ago, reason):
        handshakes.append(
            {"event_id": seed_id("handshake-failed", meter), "session_id": current_session[meter],
             "device_id": meter, "modes_offered": OFFERED[CryptoMode.pq_only],
             "mode_agreed": CryptoMode.classical, "success": False, "failure_reason": reason,
             "occurred_at": now - timedelta(minutes=minutes_ago)}
        )

    # A failed upgrade, then fallback: METER-009 (simulated) and METER-014 (automatic, unexplained).
    failed_handshake("METER-009", 20, "mlkem_handshake_failed")
    fallbacks.append({"event_id": seed_id("fallback", "METER-009"), "device_id": "METER-009",
                      "session_id": current_session["METER-009"], "fallback_type": FallbackType.simulated,
                      "occurred_at": now - timedelta(minutes=20), "alert_acknowledged": False})
    failed_handshake("METER-014", 45, "peer_rejected")
    fallbacks.append({"event_id": seed_id("fallback", "METER-014"), "device_id": "METER-014",
                      "session_id": current_session["METER-014"], "fallback_type": FallbackType.automatic,
                      "occurred_at": now - timedelta(minutes=45), "alert_acknowledged": False})

    # METER-010 was rolled back by an operator earlier; that alert is already acknowledged.
    fallbacks.append({"event_id": seed_id("fallback", "METER-010"), "device_id": "METER-010",
                      "session_id": current_session["METER-010"], "fallback_type": FallbackType.deliberate_rollback,
                      "occurred_at": now - timedelta(minutes=90), "alert_acknowledged": True})
    migrations.append({"event_id": seed_id("migration", "METER-010", "rollback"), "device_id": "METER-010",
                       "from_mode": CryptoMode.hybrid, "to_mode": CryptoMode.classical, "success": True,
                       "failure_reason": None, "occurred_at": now - timedelta(minutes=90)})

    # METER-012 is migrating right now after a first attempt timed out.
    migrations.append({"event_id": seed_id("migration", "METER-012", "failed"), "device_id": "METER-012",
                       "from_mode": CryptoMode.classical, "to_mode": CryptoMode.hybrid, "success": False,
                       "failure_reason": "timeout", "occurred_at": now - timedelta(minutes=5)})

    # Parents before children, because of the foreign keys.
    await upsert(conn, Session, sessions, "session_id")
    await upsert(conn, HandshakeEvent, handshakes, "event_id")
    await upsert(conn, MigrationEvent, migrations, "event_id")
    await upsert(conn, FallbackEvent, fallbacks, "event_id")
    print(f"OK    sessions           {len(sessions)} rows upserted")
    print(f"OK    handshake_events   {len(handshakes)} rows upserted")
    print(f"OK    migration_events   {len(migrations)} rows upserted")
    print(f"OK    fallback_events    {len(fallbacks)} rows upserted (alerts reset to their seeded state)")


async def main() -> None:
    try:
        async with get_engine().begin() as conn:  # one transaction: all or nothing
            await seed_devices(conn)
            await seed_readings(conn)
            await seed_sessions_and_events(conn)
    finally:
        await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())