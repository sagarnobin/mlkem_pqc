"""Live feed for dashboard clients: WS /ws/dashboard.

FastAPI pushes; the dashboard only listens (all actions stay on REST). Every message is

    {"type": "<event type>", "timestamp": "<UTC ISO 8601>", "payload": {...}}

Message types, in the order a gateway batch produces them:

    welcome             once, on connect: protocol version and current gateway status
    gateway_status      the gateway connected or disconnected, with the uplink mode
    telemetry           every batch: readings, the full device table, gateway buffer
    session_changed     a session opened or closed (meter or gateway uplink)
    handshake_result    one handshake attempt
    migration_completed one migration attempt, successful or not
    fallback_occurred   one fallback; the dashboard raises an alert
    key_renewal_done    one key renewal
    pong                answer to a client {"type": "ping"}
    error               the client sent something unsupported; the socket stays open

Each client gets its own bounded queue and sender task, so a slow or dead browser can
never block gateway ingest or the other dashboards. A client whose queue fills up is
disconnected (close code 1013) and is expected to reconnect and reload over REST.
"""
import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from itertools import count
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from fastapi.encoders import jsonable_encoder

from app.schemas.gateway import GatewayBatch

log = logging.getLogger(__name__)
router = APIRouter()

PROTOCOL_VERSION = 1
QUEUE_LIMIT = 256  # about two minutes of batches with a few events each
CLOSE_TRY_AGAIN_LATER = 1013

_EVENT_TYPES = (
    ("sessions", "session_changed"),
    ("handshake_events", "handshake_result"),
    ("migration_events", "migration_completed"),
    ("fallback_events", "fallback_occurred"),
    ("key_renewals", "key_renewal_done"),
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def envelope(message_type: str, payload: dict[str, Any]) -> str:
    """Serialize one message in the documented {type, timestamp, payload} format."""
    return json.dumps(
        {"type": message_type, "timestamp": _now(), "payload": jsonable_encoder(payload)},
        separators=(",", ":"),
    )


def batch_messages(batch: GatewayBatch) -> list[str]:
    """Turn one persisted gateway batch into dashboard messages."""
    messages = [
        envelope(
            "telemetry",
            {
                "batch_id": batch.batch_id,
                "sequence": batch.sequence,
                "sent_at": batch.sent_at,
                "replayed": batch.replayed,
                "gateway_buffer_held": batch.gateway_buffer_held,
                "rejected_readings": batch.rejected_readings,
                "readings": [item.model_dump() for item in batch.readings],
                "devices": [item.model_dump() for item in batch.devices],
            },
        )
    ]
    for attribute, message_type in _EVENT_TYPES:
        for item in getattr(batch, attribute):
            messages.append(envelope(message_type, item.model_dump()))
    return messages


@dataclass(eq=False)
class DashboardClient:
    websocket: WebSocket
    client_id: int
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=QUEUE_LIMIT))
    closed: bool = False


class DashboardHub:
    """Registry of connected dashboards and the fan-out of messages to them."""

    def __init__(self) -> None:
        self._clients: set[DashboardClient] = set()
        self._ids = count(1)
        self.gateway_connected = False
        self.uplink_mode: str | None = None

    @property
    def client_count(self) -> int:
        return len(self._clients)

    def register(self, websocket: WebSocket) -> DashboardClient:
        client = DashboardClient(websocket, next(self._ids))
        self._clients.add(client)
        log.info("dashboard client %s connected (%s total)", client.client_id, len(self._clients))
        return client

    def unregister(self, client: DashboardClient, reason: str) -> None:
        if client in self._clients:
            self._clients.discard(client)
            log.info(
                "dashboard client %s removed: %s (%s left)", client.client_id, reason, len(self._clients)
            )
        client.closed = True

    def gateway_status_payload(self) -> dict[str, Any]:
        return {"connected": self.gateway_connected, "uplink_mode": self.uplink_mode}

    def broadcast(self, messages: list[str]) -> None:
        """Queue messages for every client. Never blocks and never raises."""
        for client in list(self._clients):
            try:
                for message in messages:
                    client.queue.put_nowait(message)
            except asyncio.QueueFull:
                log.warning("dashboard client %s is not keeping up; disconnecting it", client.client_id)
                self.unregister(client, "queue full")
                # Wake the sender so it closes the socket; it may be blocked on an empty get.
                _drain(client.queue)
                client.queue.put_nowait(None)
            except Exception:  # one bad client must not stop the others
                log.exception("failed to queue a message for dashboard client %s", client.client_id)
                self.unregister(client, "queue error")

    def publish_batch(self, batch: GatewayBatch) -> None:
        """Called by gateway ingest after a batch is saved. Failures are logged, never raised."""
        if not self._clients:
            return
        try:
            self.broadcast(batch_messages(batch))
        except Exception:
            log.exception("could not broadcast gateway batch %s to dashboards", batch.batch_id)

    def set_gateway_status(self, connected: bool, uplink_mode: str | None) -> None:
        self.gateway_connected = connected
        self.uplink_mode = uplink_mode if connected else None
        self.broadcast([envelope("gateway_status", self.gateway_status_payload())])


def _drain(queue: asyncio.Queue) -> None:
    while True:
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            return


async def _sender(hub: DashboardHub, client: DashboardClient) -> None:
    """Deliver this client's queue in order. Ends when the client is dropped or the socket fails."""
    try:
        while True:
            message = await client.queue.get()
            if message is None:  # dropped by the hub
                await client.websocket.close(code=CLOSE_TRY_AGAIN_LATER, reason="client too slow")
                return
            await client.websocket.send_text(message)
    except Exception as exc:  # abrupt drop: the send fails
        hub.unregister(client, f"send failed: {type(exc).__name__}")


async def _handle_client_message(client: DashboardClient, text: str) -> None:
    """The dashboard only listens. Answer pings; reject anything else without closing."""
    try:
        message = json.loads(text)
    except json.JSONDecodeError:
        log.info("dashboard client %s sent invalid JSON", client.client_id)
        client.queue.put_nowait(envelope("error", {"code": "invalid_json", "detail": "message is not valid JSON"}))
        return
    message_type = message.get("type") if isinstance(message, dict) else None
    if message_type == "ping":
        client.queue.put_nowait(envelope("pong", {}))
        return
    log.info("dashboard client %s sent unsupported message type %r", client.client_id, message_type)
    client.queue.put_nowait(
        envelope(
            "error",
            {
                "code": "unsupported_message",
                "detail": "this socket only accepts {\"type\": \"ping\"}; use the REST API for actions",
                "received_type": message_type,
            },
        )
    )


@router.websocket("/ws/dashboard")
async def dashboard_websocket(websocket: WebSocket) -> None:
    hub: DashboardHub = websocket.app.state.dashboard_hub
    await websocket.accept()
    client = hub.register(websocket)
    client.queue.put_nowait(
        envelope("welcome", {"protocol_version": PROTOCOL_VERSION, "gateway": hub.gateway_status_payload()})
    )
    sender = asyncio.create_task(_sender(hub, client))
    try:
        while not client.closed:
            receive = asyncio.create_task(websocket.receive_text())
            done, _ = await asyncio.wait({receive, sender}, return_when=asyncio.FIRST_COMPLETED)
            if sender in done:  # dropped by the hub or the send failed
                receive.cancel()
                break
            try:
                await _handle_client_message(client, receive.result())
            except asyncio.QueueFull:
                hub.unregister(client, "queue full")
                break
    except WebSocketDisconnect as exc:
        hub.unregister(client, f"client closed ({exc.code})")
    except Exception as exc:
        log.warning("dashboard client %s ended: %s: %s", client.client_id, type(exc).__name__, exc)
        hub.unregister(client, "receive failed")
    finally:
        hub.unregister(client, "connection finished")
        if not sender.done():
            sender.cancel()
            try:
                await sender
            except (asyncio.CancelledError, Exception):
                pass
