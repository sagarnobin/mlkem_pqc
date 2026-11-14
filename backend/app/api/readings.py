from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import select, true
from sqlalchemy.orm import aliased

from app.api.deps import SessionDep
from app.db.models import Device, Reading
from app.schemas.reading import ReadingOut, ReadingsPage

router = APIRouter(prefix="/readings", tags=["readings"])


@router.get("", response_model=ReadingsPage)
async def list_readings(
    session: SessionDep,
    sensor_id: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    delayed: bool | None = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """Reading history, newest first. Filter by meter, time range (ISO 8601, e.g. 2026-11-14T12:00:00Z) and delayed flag."""
    if since and until and since > until:
        raise HTTPException(status_code=422, detail="'since' must not be later than 'until'")

    stmt = select(Reading)
    if sensor_id is not None:
        stmt = stmt.where(Reading.sensor_id == sensor_id)
    if since is not None:
        stmt = stmt.where(Reading.timestamp >= since)
    if until is not None:
        stmt = stmt.where(Reading.timestamp <= until)
    if delayed is not None:
        stmt = stmt.where(Reading.delayed == delayed)

    # Fetch one extra row to learn whether another page exists, without a slow COUNT(*).
    stmt = stmt.order_by(Reading.timestamp.desc(), Reading.sensor_id).limit(limit + 1).offset(offset)
    rows = (await session.execute(stmt)).scalars().all()

    items = rows[:limit]
    return ReadingsPage(
        items=items,
        count=len(items),
        limit=limit,
        offset=offset,
        has_more=len(rows) > limit,
    )


@router.get("/latest", response_model=list[ReadingOut])
async def latest_readings(session: SessionDep):
    """The most recent reading of each meter, for the dashboard live view."""
    # For each device, pick its newest reading. LATERAL runs that small lookup once per device,
    # using the (sensor_id, timestamp DESC) index, so it stays fast however large the table grows.
    newest = (
        select(Reading)
        .where(Reading.sensor_id == Device.device_id)
        .order_by(Reading.timestamp.desc())
        .limit(1)
        .lateral("newest")
    )
    reading = aliased(Reading, newest)
    stmt = select(reading).select_from(Device).join(newest, true()).order_by(reading.sensor_id)
    return (await session.execute(stmt)).scalars().all()