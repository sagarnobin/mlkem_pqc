from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Device,
    FallbackEvent,
    GatewayPolicy,
    HandshakeEvent,
    KeyRenewal,
    MigrationEvent,
    Reading,
)
from app.db.models import Session as SessionModel
from app.schemas.gateway import GatewayBatch


async def persist_batch(session: AsyncSession, batch: GatewayBatch) -> None:
    """Persist one validated gateway batch atomically and idempotently."""
    if batch.devices:
        rows = [
            {
                **device.model_dump(),
                "updated_at": datetime.now(timezone.utc),
            }
            for device in batch.devices
        ]
        statement = insert(Device).values(rows)
        update_values = {
            column: getattr(statement.excluded, column)
            for column in (
                "display_name",
                "firmware_version",
                "status",
                "current_mode",
                "target_mode",
                "ml_kem_capable",
                "buffer_held",
                "next_renewal_at",
                "session_id",
                "updated_at",
            )
        }
        update_values["last_reading_at"] = func.greatest(
            Device.last_reading_at, statement.excluded.last_reading_at
        )
        statement = statement.on_conflict_do_update(
            index_elements=[Device.device_id],
            set_=update_values,
        )
        await session.execute(statement)

    if batch.sessions:
        rows = [item.model_dump() for item in batch.sessions]
        statement = insert(SessionModel).values(rows)
        statement = statement.on_conflict_do_update(
            index_elements=[SessionModel.session_id],
            set_={
                column: getattr(statement.excluded, column)
                for column in (
                    "participant_a",
                    "participant_b",
                    "mode",
                    "started_at",
                    "ended_at",
                    "end_reason",
                )
            },
        )
        await session.execute(statement)

    event_sets = (
        (HandshakeEvent, batch.handshake_events, HandshakeEvent.event_id),
        (MigrationEvent, batch.migration_events, MigrationEvent.event_id),
        (FallbackEvent, batch.fallback_events, FallbackEvent.event_id),
        (KeyRenewal, batch.key_renewals, KeyRenewal.renewal_id),
    )
    for model, records, key in event_sets:
        if records:
            statement = insert(model).values([item.model_dump() for item in records])
            await session.execute(statement.on_conflict_do_nothing(index_elements=[key]))

    if batch.readings:
        statement = insert(Reading).values([item.model_dump() for item in batch.readings])
        await session.execute(
            statement.on_conflict_do_nothing(
                index_elements=[Reading.sensor_id, Reading.timestamp],
            )
        )

    await session.commit()


async def get_or_create_policy(session: AsyncSession) -> GatewayPolicy:
    result = await session.execute(select(GatewayPolicy).order_by(GatewayPolicy.set_at.desc()).limit(1))
    policy = result.scalars().first()
    if policy is None:
        policy = GatewayPolicy()
        session.add(policy)
        await session.flush()
    return policy


def policy_message(policy: GatewayPolicy) -> dict:
    return {
        "type": "policy",
        "set_by": policy.set_by,
        "policy": {
            "allow_classical_fallback": policy.allow_classical_fallback,
            "allow_classical_only_meters": policy.allow_classical_only_meters,
            "min_required_mode": policy.min_required_mode.value,
        },
    }
