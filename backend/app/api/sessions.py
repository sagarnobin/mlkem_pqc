import uuid

from fastapi import APIRouter, HTTPException
from sqlalchemy import or_, select

from app.api.deps import LimitParam, OffsetParam, SessionDep
from app.db.models import HandshakeEvent
from app.db.models import Session as SessionModel
from app.schemas.session import SessionDetail, SessionOut

router = APIRouter(prefix="/sessions", tags=["sessions"])


@router.get("", response_model=list[SessionOut])
async def list_sessions(
    session: SessionDep,
    active: bool | None = None,
    participant: str | None = None,
    limit: LimitParam = 50,
    offset: OffsetParam = 0,
):
    """Sessions, newest first. active=true shows only open sessions. participant matches either side (e.g. METER-004 or GATEWAY)."""
    stmt = select(SessionModel)
    if active is True:
        stmt = stmt.where(SessionModel.ended_at.is_(None))
    elif active is False:
        stmt = stmt.where(SessionModel.ended_at.is_not(None))
    if participant is not None:
        stmt = stmt.where(or_(SessionModel.participant_a == participant, SessionModel.participant_b == participant))
    stmt = stmt.order_by(SessionModel.started_at.desc()).limit(limit).offset(offset)
    return (await session.execute(stmt)).scalars().all()


@router.get("/{session_id}", response_model=SessionDetail)
async def get_session_detail(session_id: uuid.UUID, session: SessionDep):
    """One session with its handshake result(s)."""
    found = await session.get(SessionModel, session_id)
    if found is None:
        raise HTTPException(status_code=404, detail=f"session {session_id} not found")
    handshakes = (
        await session.execute(
            select(HandshakeEvent).where(HandshakeEvent.session_id == session_id).order_by(HandshakeEvent.occurred_at)
        )
    ).scalars().all()
    base = SessionOut.model_validate(found).model_dump(exclude={"active"})
    return SessionDetail(**base, handshakes=handshakes)