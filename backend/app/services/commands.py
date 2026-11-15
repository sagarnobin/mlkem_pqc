"""Turn an accepted REST request into a message for the gateway."""
import uuid
from typing import Any

from fastapi import HTTPException

from app.schemas.command import CommandAccepted
from app.services.gateway_link import GatewayNotConnected, gateway_link


async def _send(message: dict[str, Any]) -> None:
    try:
        await gateway_link.send(message)
    except GatewayNotConnected:
        raise HTTPException(status_code=503, detail="gateway not connected") from None


async def send_device_command(device_id: str, command: str, params: dict[str, Any] | None = None) -> CommandAccepted:
    """A command for one meter. It travels FastAPI -> gateway -> meter."""
    command_id = uuid.uuid4()
    await _send(
        {
            "type": "command",
            "command_id": str(command_id),
            "device_id": device_id,
            "command": command,
            "params": params or {},
        }
    )
    return CommandAccepted(command_id=command_id, device_id=device_id, command=command)


async def send_renew_keys() -> CommandAccepted:
    """Ask the gateway to renew the keys of its session with FastAPI now."""
    command_id = uuid.uuid4()
    await _send({"type": "renew_keys", "command_id": str(command_id)})
    return CommandAccepted(command_id=command_id, device_id=None, command="renew_keys")