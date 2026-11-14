from fastapi import APIRouter, HTTPException
from sqlalchemy import select

from app.api.deps import SessionDep
from app.db.models import Device
from app.schemas.device import DeviceOut

router = APIRouter(prefix="/devices", tags=["devices"])


@router.get("", response_model=list[DeviceOut])
async def list_devices(session: SessionDep):
    """Full fleet with current status and mode."""
    result = await session.execute(select(Device).order_by(Device.device_id))
    return result.scalars().all()


@router.get("/{device_id}", response_model=DeviceOut)
async def get_device(device_id: str, session: SessionDep):
    """One meter by ID, for example METER-001."""
    device = await session.get(Device, device_id)
    if device is None:
        raise HTTPException(status_code=404, detail=f"device {device_id} not found")
    return device