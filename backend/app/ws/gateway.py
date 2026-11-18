import asyncio
import json
import logging
from dataclasses import dataclass

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from app.core.config import get_settings
from app.db.session import session_context
from app.schemas.gateway import GatewayBatch
from app.services.gateway import get_or_create_policy, persist_batch, policy_message
from app.services.gateway_link import gateway_link

log = logging.getLogger(__name__)
router = APIRouter()


class StarletteWebSocket:
    """Adapt Starlette's WebSocket API to the shared protocol channel."""

    def __init__(self, websocket: WebSocket, first_message: str | None = None) -> None:
        self.websocket = websocket
        self.first_message = first_message

    async def send(self, message: str) -> None:
        await self.websocket.send_text(message)

    async def recv(self) -> str:
        if self.first_message is not None:
            message, self.first_message = self.first_message, None
            return message
        return await self.websocket.receive_text()

    async def close(self) -> None:
        await self.websocket.close()


@dataclass
class GatewayConnection:
    gateway_id: str
    websocket: WebSocket
    channel: object
    session: object | None
    send_lock: asyncio.Lock

    async def send(self, message: dict) -> None:
        async with self.send_lock:
            if self.session is None:
                await self.channel.send(message)
            else:
                await self.session.send(self.channel, message)


class GatewayConnections:
    def __init__(self) -> None:
        self._connections: dict[str, GatewayConnection] = {}

    def register(self, connection: GatewayConnection) -> bool:
        if connection.gateway_id in self._connections:
            return False
        self._connections[connection.gateway_id] = connection
        return True

    def unregister(self, connection: GatewayConnection) -> None:
        if self._connections.get(connection.gateway_id) is connection:
            del self._connections[connection.gateway_id]

    async def send(self, gateway_id: str, message: dict) -> None:
        connection = self._connections.get(gateway_id)
        if connection is None:
            raise LookupError(f"gateway {gateway_id} is not connected")
        await connection.send(message)

    def is_connected(self, gateway_id: str) -> bool:
        return gateway_id in self._connections


class LegacyCommandSocket:
    """Translate the existing per-device API commands to the gateway protocol."""

    def __init__(self, connection: GatewayConnection) -> None:
        self.connection = connection

    async def send_json(self, message: dict) -> None:
        if message.get("type") == "renew_keys":
            target, command, params = "all", "renew_keys", {}
        else:
            target = message.get("target", message.get("device_id", "all"))
            command = message.get("command", "")
            params = message.get("params", {}) or {}
            if command in {"migrate", "rollback"}:
                command = "request_migration"
                params = {"to_mode": params.get("target_mode", "classical")}
            elif command == "simulate_outage":
                params = {"enabled": True}

        await self.connection.send(
            {
                "type": "command",
                "command_id": str(message.get("command_id", "")),
                "target": target,
                "command": command,
                "params": params,
            }
        )


async def _receive_message(connection: GatewayConnection) -> dict:
    if connection.session is None:
        return await connection.channel.recv()
    frame = await connection.channel.recv()
    return connection.session.unpack(frame)


@router.websocket("/ws/gateway")
async def gateway_websocket(websocket: WebSocket) -> None:
    settings = get_settings()
    await websocket.accept()
    connection: GatewayConnection | None = None
    legacy_socket: LegacyCommandSocket | None = None
    announced = False  # whether dashboards were told this gateway is connected

    try:
        from pqc_common.models import CryptoMode
        from pqc_common.protocol import (
            WebSocketChannel,
            server_handshake,
            server_rekey,
        )
        from pqc_common.protocol.messages import BATCH, BATCH_ACK, GATEWAY_HELLO, REKEY_INIT

        adapter = StarletteWebSocket(websocket)
        channel = WebSocketChannel(adapter, peer="gateway")
        secure_session = None
        first_message = None
        gateway_id = settings.gateway_id
        if settings.allow_plain_gateway_uplink:
            first_text = await adapter.recv()
            first_message = json.loads(first_text)
            if first_message.get("type") == "client_hello":
                adapter.first_message = first_text
                outcome = await server_handshake(
                    channel,
                    websocket.app.state.gateway_identity,
                    choose_mode=lambda offered, preferred, _peer: _choose_uplink_mode(
                        offered, preferred, settings.gateway_min_mode
                    ),
                    timeout=settings.gateway_handshake_timeout,
                )
                secure_session = outcome.session
                gateway_id = outcome.peer_id
        else:
            outcome = await server_handshake(
                channel,
                websocket.app.state.gateway_identity,
                choose_mode=lambda offered, preferred, _peer: _choose_uplink_mode(
                    offered, preferred, settings.gateway_min_mode
                ),
                timeout=settings.gateway_handshake_timeout,
            )
            secure_session = outcome.session
            gateway_id = outcome.peer_id

        if gateway_id != settings.gateway_id:
            await websocket.close(code=1008, reason="unrecognized gateway identity")
            return

        connection = GatewayConnection(gateway_id, websocket, channel, secure_session, asyncio.Lock())
        if not websocket.app.state.gateway_connections.register(connection):
            await websocket.close(code=1008, reason="gateway is already connected")
            return
        legacy_socket = LegacyCommandSocket(connection)
        gateway_link.attach(legacy_socket)

        message = first_message if secure_session is None and first_message is not None \
            else await _receive_message(connection)
        if message.get("type") != GATEWAY_HELLO or message.get("gateway_id") != gateway_id:
            await websocket.close(code=1008, reason="invalid gateway hello")
            return
        if message.get("uplink_mode") == "plain" and not settings.allow_plain_gateway_uplink:
            await websocket.close(code=1008, reason="plaintext uplink is disabled")
            return

        async with session_context() as db:
            policy = await get_or_create_policy(db)
            await db.commit()
        await connection.send(policy_message(policy))
        log.info("gateway %s connected using %s uplink", gateway_id, message.get("uplink_mode"))
        dashboard_hub = websocket.app.state.dashboard_hub
        dashboard_hub.set_gateway_status(
            True, secure_session.mode.value if secure_session is not None else "plain"
        )
        announced = True

        while True:
            message = await _receive_message(connection)
            if message.get("type") == REKEY_INIT and connection.session is not None:
                # The gateway renews its session keys (hourly, or when an operator asks).
                # The renewal itself is recorded in the gateway's next batch.
                async with connection.send_lock:
                    await server_rekey(connection.channel, connection.session, message)
                log.info("gateway %s renewed its session keys", gateway_id)
                continue
            if message.get("type") != BATCH:
                log.warning("gateway %s sent unexpected message type %r", gateway_id, message.get("type"))
                continue
            try:
                batch = GatewayBatch.model_validate(message)
                if batch.gateway_id != gateway_id:
                    raise ValueError("batch gateway_id does not match authenticated identity")
            except (ValidationError, ValueError) as exc:
                log.warning("invalid batch from gateway %s: %s", gateway_id, exc)
                await websocket.close(code=1008, reason="invalid batch")
                return

            async with session_context() as db:
                await persist_batch(db, batch)
            await connection.send({"type": BATCH_ACK, "batch_id": str(batch.batch_id)})
            # Only saved batches go to the dashboards, so the live feed never shows data the
            # REST API cannot return. publish_batch never raises.
            dashboard_hub.publish_batch(batch)
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        # Protocol failures must terminate the session; they are not retried on this socket.
        log.warning("gateway WebSocket ended: %s: %s", type(exc).__name__, exc)
        if websocket.client_state.value == 1:
            await websocket.close(code=1011, reason="gateway session failed")
    finally:
        if connection is not None:
            websocket.app.state.gateway_connections.unregister(connection)
        if legacy_socket is not None:
            gateway_link.detach(legacy_socket)
        if announced:
            websocket.app.state.dashboard_hub.set_gateway_status(False, None)


def _choose_uplink_mode(offered: list[str], preferred: str, minimum: str):
    from pqc_common.models import CryptoMode, mode_rank
    from pqc_common.protocol.messages import Reason

    try:
        available = [CryptoMode(mode) for mode in offered]
        floor = CryptoMode(minimum)
        wanted = CryptoMode(preferred)
    except ValueError:
        return None, Reason.PROTOCOL_ERROR

    allowed = [mode for mode in available if mode_rank(mode) >= mode_rank(floor)]
    if not allowed:
        return None, Reason.POLICY_REQUIRES_PQ
    return (wanted if wanted in allowed else max(allowed, key=mode_rank)), None
