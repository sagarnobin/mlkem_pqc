import uuid

from fastapi import APIRouter, HTTPException
from sqlalchemy import select

from app.api.deps import LimitParam, OffsetParam, SessionDep
from app.db.models import FallbackEvent, HandshakeEvent, MigrationEvent
from app.schemas.event import FallbackEventOut, HandshakeEventOut, MigrationEventOut

router = APIRouter(tags=["events"])


@router.get("/handshake-events", response_model=list[HandshakeEventOut])
async def list_handshake_events(
    session: SessionDep,
    device_id: str | None = None,
    session_id: uuid.UUID | None = None,
    success: bool | None = None,
    limit: LimitParam = 50,
    offset: OffsetParam = 0,
):
    """Handshake attempts, newest first. success=false shows only failures."""
    stmt = select(HandshakeEvent)
    if device_id is not None:
        stmt = stmt.where(HandshakeEvent.device_id == device_id)
    if session_id is not None:
        stmt = stmt.where(HandshakeEvent.session_id == session_id)
    if success is not None:
        stmt = stmt.where(HandshakeEvent.success == success)
    stmt = stmt.order_by(HandshakeEvent.occurred_at.desc()).limit(limit).offset(offset)
    return (await session.execute(stmt)).scalars().all()


@router.get("/migration-events", response_model=list[MigrationEventOut])
async def list_migration_events(
    session: SessionDep,
    device_id: str | None = None,
    success: bool | None = None,
    limit: LimitParam = 50,
    offset: OffsetParam = 0,
):
    """Migration history, newest first."""
    stmt = select(MigrationEvent)
    if device_id is not None:
        stmt = stmt.where(MigrationEvent.device_id == device_id)
    if success is not None:
        stmt = stmt.where(MigrationEvent.success == success)
    stmt = stmt.order_by(MigrationEvent.occurred_at.desc()).limit(limit).offset(offset)
    return (await session.execute(stmt)).scalars().all()


@router.get("/fallback-events", response_model=list[FallbackEventOut])
async def list_fallback_events(
    session: SessionDep,
    device_id: str | None = None,
    acknowledged: bool | None = None,
    limit: LimitParam = 50,
    offset: OffsetParam = 0,
):
    """Fallbacks with unacknowledged alerts first, then newest first."""
    stmt = select(FallbackEvent)
    if device_id is not None:
        stmt = stmt.where(FallbackEvent.device_id == device_id)
    if acknowledged is not None:
        stmt = stmt.where(FallbackEvent.alert_acknowledged == acknowledged)
    stmt = (
        stmt.order_by(FallbackEvent.alert_acknowledged, FallbackEvent.occurred_at.desc())  # false sorts before true
        .limit(limit)
        .offset(offset)
    )
    return (await session.execute(stmt)).scalars().all()


@router.patch("/fallback-events/{event_id}/acknowledge", response_model=FallbackEventOut)
async def acknowledge_fallback(event_id: uuid.UUID, session: SessionDep):
    """Mark a fallback alert as acknowledged. Safe to call twice."""
    event = await session.get(FallbackEvent, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail=f"fallback event {event_id} not found")
    if not event.alert_acknowledged:
        event.alert_acknowledged = True
        await session.commit()  # writes are not saved until we commit
    return event