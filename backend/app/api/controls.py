from fastapi import APIRouter, HTTPException

from app.api.deps import SessionDep
from app.db.enums import CryptoMode, DeviceStatus
from app.db.models import Device
from app.schemas.command import CommandAccepted, SimulateFailureBody
from app.services.commands import send_device_command, send_renew_keys
from app.services.policy import get_current_policy

# Two groups in the API docs, as agreed: real protocol commands and simulator-only controls.
protocol = APIRouter(tags=["controls: protocol"])
simulator = APIRouter(prefix="/devices/{device_id}", tags=["controls: simulator only"])

ERRORS = {
    404: {"description": "device not found"},
    409: {"description": "the command does not make sense in the device's current state"},
    503: {"description": "gateway not connected"},
}

NEXT_MODE = {CryptoMode.classical: CryptoMode.hybrid, CryptoMode.hybrid: CryptoMode.pq_only}


async def _get_device(session, device_id: str) -> Device:
    device = await session.get(Device, device_id)
    if device is None:
        raise HTTPException(status_code=404, detail=f"device {device_id} not found")
    return device


def _conflict(message: str) -> HTTPException:
    return HTTPException(status_code=409, detail=message)


# ---- protocol commands -----------------------------------------------------------------


@protocol.post("/devices/{device_id}/migrate", status_code=202, response_model=CommandAccepted, responses=ERRORS)
async def migrate(device_id: str, session: SessionDep):
    """Ask a meter to move to the next mode: classical, then hybrid, then pure ML-KEM."""
    device = await _get_device(session, device_id)
    if device.status == DeviceStatus.offline:
        raise _conflict(f"{device_id} is offline")
    if device.status == DeviceStatus.migrating:
        raise _conflict(f"{device_id} is already migrating")
    target = NEXT_MODE.get(device.current_mode)
    if target is None:
        raise _conflict(f"{device_id} is already in {device.current_mode.value}, there is nothing further to migrate to")
    return await send_device_command(device_id, "migrate", {"target_mode": target.value})


@protocol.post("/devices/{device_id}/rollback", status_code=202, response_model=CommandAccepted, responses=ERRORS)
async def rollback(device_id: str, session: SessionDep):
    """Force a meter back to classical. Not allowed when the gateway policy requires a stronger minimum."""
    device = await _get_device(session, device_id)
    if device.status == DeviceStatus.offline:
        raise _conflict(f"{device_id} is offline")
    if device.status == DeviceStatus.migrating:
        raise _conflict(f"{device_id} is migrating")
    if device.current_mode == CryptoMode.classical:
        raise _conflict(f"{device_id} is already classical")
    policy = await get_current_policy(session)
    if policy is not None and policy.min_required_mode != CryptoMode.classical:
        raise _conflict(
            f"gateway policy requires at least {policy.min_required_mode.value}, so classical is not allowed"
        )
    return await send_device_command(device_id, "rollback", {"target_mode": CryptoMode.classical.value})


@protocol.post("/gateway/renew-keys", status_code=202, response_model=CommandAccepted, responses={503: ERRORS[503]})
async def renew_gateway_keys():
    """Renew the keys of the gateway-to-FastAPI session now, instead of waiting for the timer."""
    return await send_renew_keys()


# ---- simulator-only controls (they exist because the meters are simulated) ---------------


@simulator.post("/start", status_code=202, response_model=CommandAccepted, responses=ERRORS)
async def start_meter(device_id: str, session: SessionDep):
    """Start a stopped meter: it begins sending readings again."""
    device = await _get_device(session, device_id)
    if device.status != DeviceStatus.offline:
        raise _conflict(f"{device_id} is already running ({device.status.value})")
    return await send_device_command(device_id, "start")


@simulator.post("/stop", status_code=202, response_model=CommandAccepted, responses=ERRORS)
async def stop_meter(device_id: str, session: SessionDep):
    """Stop a running meter: its readings stop and it goes offline."""
    device = await _get_device(session, device_id)
    if device.status == DeviceStatus.offline:
        raise _conflict(f"{device_id} is already stopped")
    return await send_device_command(device_id, "stop")


@simulator.post("/simulate-outage", status_code=202, response_model=CommandAccepted, responses=ERRORS)
async def simulate_outage(device_id: str, session: SessionDep):
    """Cut the meter's link to the gateway. It keeps measuring and buffers readings."""
    device = await _get_device(session, device_id)
    if device.status == DeviceStatus.offline:
        raise _conflict(f"{device_id} is already offline")
    return await send_device_command(device_id, "simulate_outage")


@simulator.post("/simulate-mlkem-failure", status_code=202, response_model=CommandAccepted, responses=ERRORS)
async def simulate_mlkem_failure(device_id: str, session: SessionDep, body: SimulateFailureBody | None = None):
    """Make the meter's next ML-KEM handshake fail, so it falls back to classical."""
    device = await _get_device(session, device_id)
    if device.status == DeviceStatus.offline:
        raise _conflict(f"{device_id} is offline")
    reason = (body or SimulateFailureBody()).reason
    return await send_device_command(device_id, "simulate_mlkem_failure", {"reason": reason})