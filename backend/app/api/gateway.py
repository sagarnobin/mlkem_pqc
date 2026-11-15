from datetime import datetime, timezone
import uuid

from fastapi import APIRouter, HTTPException, Request

from app.api.deps import SessionDep
from app.db.models import Device
from app.schemas.gateway import GatewayCommandIn, GatewayPolicyIn
from app.schemas.policy import PolicyOut
from app.services.gateway import get_or_create_policy, policy_message

router = APIRouter(prefix="/gateway", tags=["gateway"])

_COMMANDS = {
    "request_migration",
    "renew_keys",
    "start",
    "stop",
    "force_legacy",
    "simulate_outage",
    "simulate_mlkem_failure",
}


def _validate_command(command: GatewayCommandIn) -> dict:
    params = command.params
    if command.command == "request_migration":
        mode = params.get("to_mode")
        if mode not in {"classical", "hybrid", "pq_only"}:
            raise HTTPException(status_code=422, detail="request_migration requires a valid params.to_mode")
    elif command.command in {"force_legacy", "simulate_outage"}:
        if "enabled" not in params or not isinstance(params["enabled"], bool):
            raise HTTPException(status_code=422, detail=f"{command.command} requires a boolean params.enabled")
    elif command.command == "simulate_mlkem_failure":
        if not isinstance(params.get("reason"), str) or not params["reason"]:
            raise HTTPException(status_code=422, detail="simulate_mlkem_failure requires a params.reason")
    elif command.command in {"renew_keys", "start", "stop"} and params:
        raise HTTPException(status_code=422, detail=f"{command.command} does not accept params")
    return params


def _validate_policy(policy, values: dict) -> None:
    min_mode = values.get("min_required_mode", policy.min_required_mode)
    allow_fallback = values.get("allow_classical_fallback", policy.allow_classical_fallback)
    allow_legacy = values.get("allow_classical_only_meters", policy.allow_classical_only_meters)
    if min_mode.value != "classical" and (allow_fallback or allow_legacy):
        raise HTTPException(
            status_code=422,
            detail=(
                "min_required_mode above 'classical' forbids classical sessions, so "
                "allow_classical_fallback and allow_classical_only_meters must both be false"
            ),
        )


@router.get("/policy", response_model=PolicyOut)
async def read_gateway_policy(session: SessionDep):
    policy = await get_or_create_policy(session)
    await session.commit()
    return policy


@router.put("/policy")
async def update_gateway_policy(payload: GatewayPolicyIn, request: Request, session: SessionDep):
    values = payload.model_dump(exclude={"set_by"}, exclude_none=True)
    policy = await get_or_create_policy(session)
    _validate_policy(policy, values)

    for field, value in values.items():
        setattr(policy, field, value)
    if values:
        policy.set_by = payload.set_by
        policy.set_at = datetime.now(timezone.utc)
    await session.commit()

    message = policy_message(policy)
    connections = request.app.state.gateway_connections
    delivery = "queued"
    if connections.is_connected(request.app.state.settings.gateway_id):
        try:
            await connections.send(request.app.state.settings.gateway_id, message)
            delivery = "sent"
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"policy saved but gateway send failed: {type(exc).__name__}") from exc

    return {
        "policy_id": policy.policy_id,
        "allow_classical_fallback": policy.allow_classical_fallback,
        "allow_classical_only_meters": policy.allow_classical_only_meters,
        "min_required_mode": policy.min_required_mode,
        "set_at": policy.set_at,
        "set_by": policy.set_by,
        "delivery": delivery,
    }


@router.post("/commands", status_code=202)
async def send_gateway_command(payload: GatewayCommandIn, request: Request, session: SessionDep):
    if payload.command not in _COMMANDS:
        raise HTTPException(status_code=422, detail="unsupported gateway command")
    params = _validate_command(payload)
    target = payload.target
    if target.lower() != "all":
        device = await session.get(Device, target)
        if device is None:
            raise HTTPException(status_code=404, detail=f"device {target} not found")
    gateway_id = request.app.state.settings.gateway_id
    command_id = str(uuid.uuid4())
    message = {
        "type": "command",
        "command_id": command_id,
        "target": "all" if target.lower() == "all" else target,
        "command": payload.command,
        "params": params,
    }
    try:
        await request.app.state.gateway_connections.send(gateway_id, message)
    except LookupError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"command send failed: {type(exc).__name__}") from exc
    return {"command_id": command_id, "status": "sent", "target": message["target"]}
