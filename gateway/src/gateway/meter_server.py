"""The meter side of the gateway: one terminated session per meter.

Each meter gets its own handshake, its own keys and its own record counter. The gateway
decrypts, checks, and drops the readings into the shared batch, which is where the
per-meter identity stops: after this point FastAPI has to trust the gateway.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid

from pqc_common.crypto import Identity
from pqc_common.models import CryptoMode, DeviceStatus, RenewalTrigger
from pqc_common.protocol import (
    ChannelClosed,
    FrameReader,
    HandshakeFailed,
    ProtocolError,
    Reason,
    RecordError,
    TcpChannel,
    server_handshake,
    server_rekey,
)
from pqc_common.protocol.messages import (
    COMMAND,
    COMMAND_ACK,
    CONFIRM,
    DEVICE_STATUS,
    GOODBYE,
    HEARTBEAT,
    READINGS,
    REKEY_INIT,
)
from pqc_common.timeutil import now

from gateway.config import GatewayConfig
from gateway.state import GatewayState
from gateway.validation import validate_reading

log = logging.getLogger("gateway.meters")


def renewal_trigger(value: object) -> RenewalTrigger:
    """The trigger a REKEY_INIT names. Older meters send none, which means the timer."""
    try:
        return RenewalTrigger(value)
    except ValueError:
        return RenewalTrigger.scheduled


class MeterServer:
    def __init__(self, config: GatewayConfig, state: GatewayState, identity: Identity) -> None:
        self.config = config
        self.state = state
        self.identity = identity
        self._server: asyncio.AbstractServer | None = None

    async def run(self) -> None:
        self._server = await asyncio.start_server(
            self._handle_connection, self.config.listen_host, self.config.listen_port
        )
        log.info("listening for meters on %s:%d", self.config.listen_host, self.config.listen_port)
        async with self._server:
            await self._server.serve_forever()

    # --------------------------------------------------------------- connection

    async def _handle_connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        channel = TcpChannel(reader, writer)
        started = now()
        device_id: str | None = None
        try:
            outcome = await server_handshake(
                channel,
                self.identity,
                choose_mode=self._choose_mode,
                policy_snapshot=self.state.policy.snapshot(),
                timeout=self.config.handshake_timeout,
            )
        except HandshakeFailed as failure:
            self._record_failed_handshake(failure, started)
            await channel.close()
            return
        except (ProtocolError, ChannelClosed) as exc:
            log.warning("handshake from %s went wrong: %s", channel.peer, exc)
            await channel.close()
            return

        device_id = outcome.peer_id
        session = outcome.session
        self.state.open_session(device_id, outcome.session_id, outcome.mode_agreed, started)
        self.state.add_handshake(
            session_id=outcome.session_id,
            device_id=device_id,
            modes_offered=outcome.modes_offered,
            mode_agreed=outcome.mode_agreed,
            success=True,
        )
        device = self.state.device(device_id)
        device.status = DeviceStatus.online
        device.current_mode = outcome.mode_agreed
        device.session_id = outcome.session_id
        if outcome.peer_firmware:
            device.firmware_version = outcome.peer_firmware
        self.state.last_mode[device_id] = outcome.mode_agreed
        self.state.connected.add(device_id)
        log.info("%s connected in %s mode (session %s)", device_id, outcome.mode_agreed.value,
                 outcome.session_id[:8])

        frames = FrameReader(channel)
        sender = asyncio.create_task(self._send_commands(device_id, session, channel), name=f"cmd-{device_id}")
        end_reason = Reason.LINK_DOWN
        try:
            end_reason = await self._receive(device_id, session, channel, frames)
        except (ChannelClosed, ProtocolError, RecordError, OSError) as exc:
            end_reason = Reason.RECORD_AUTHENTICATION_FAILED if isinstance(exc, RecordError) else Reason.LINK_DOWN
            log.info("%s session ended: %s", device_id, exc)
        finally:
            sender.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await sender
            await frames.aclose()
            await channel.close()
            self.state.close_session(device_id, outcome.session_id, outcome.mode_agreed, end_reason)
            # A migration closes the old session and keeps the meter online on the new one.
            if end_reason != Reason.MIGRATION and self.state.device(device_id).session_id == outcome.session_id:
                self.state.mark_offline(device_id)
            log.info("%s disconnected (%s)", device_id, end_reason)

    def _choose_mode(self, modes_offered: list[str], preferred: str, client_id: str):
        return self.state.policy.choose(
            modes_offered, preferred, client_id, last_mode=self.state.last_mode.get(client_id)
        )

    def _record_failed_handshake(self, failure: HandshakeFailed, started) -> None:
        """A failed handshake is still an event. It needs a session row to hang from."""
        session_id = failure.session_id or str(uuid.uuid4())
        mode = failure.mode_agreed or CryptoMode.classical
        device_id = failure.peer_id or None
        if device_id:
            # The event references this meter, so the device row has to exist before it.
            device = self.state.device(device_id)
            # A failed migration leaves the meter on its old session, which is still up. Only
            # a meter with no live session (a failed first connection) is offline.
            if device_id not in self.state.connected:
                device.status = DeviceStatus.offline
            if failure.peer_firmware:
                device.firmware_version = failure.peer_firmware
        self.state.open_session(device_id, session_id, mode, started)
        self.state.close_session(device_id, session_id, mode, failure.reason)
        self.state.add_handshake(
            session_id=session_id,
            device_id=device_id,
            modes_offered=failure.modes_offered or [mode.value],
            mode_agreed=mode,
            success=False,
            failure_reason=failure.reason,
        )
        log.warning("handshake failed for %s: %s", device_id or "an unknown meter", failure.reason)

    # ------------------------------------------------------------------ receive

    async def _receive(self, device_id: str, session, channel, frames: FrameReader) -> str:
        while True:
            frame = await frames.next(self.config.idle_timeout)
            if frame is None:
                log.warning("%s went quiet for %.0fs", device_id, self.config.idle_timeout)
                return Reason.TIMEOUT
            message = session.unpack(frame)
            kind = message.get("type")

            if kind == READINGS:
                self._take_readings(device_id, message)
            elif kind == DEVICE_STATUS:
                self._take_status(device_id, session.session_id, message)
            elif kind == REKEY_INIT:
                await server_rekey(channel, session, message)
                trigger = renewal_trigger(message.get("trigger"))
                self.state.add_renewal(session.session_id, trigger)
                log.info("%s renewed its session keys (%s)", device_id, trigger.value)
            elif kind == COMMAND_ACK:
                log.info("%s acknowledged a command: %s", device_id, message.get("detail"))
            elif kind == GOODBYE:
                return str(message.get("reason", Reason.LINK_DOWN))
            elif kind in (HEARTBEAT, CONFIRM):
                continue
            else:
                log.debug("%s sent an unexpected %s record", device_id, kind)

    def _take_readings(self, device_id: str, message: dict) -> None:
        records = message.get("records") or []
        seen = self.state.seen_for(device_id)
        timestamp = now()
        accepted = 0
        for record in records:
            reading, reason = validate_reading(
                record,
                device_id=device_id,
                now=timestamp,
                seen=seen,
                value_min=self.config.value_min,
                value_max=self.config.value_max,
                max_clock_skew=self.config.max_clock_skew,
                max_age=self.config.max_reading_age,
            )
            if reading is None:
                self.state.reject_reading(device_id, reason or Reason.PROTOCOL_ERROR)
                continue
            self.state.add_reading(reading)
            accepted += 1

        device = self.state.device(device_id)
        if "buffer_held" in message:
            device.buffer_held = int(message.get("buffer_held") or 0)
        if message.get("current_mode"):
            device.current_mode = CryptoMode(message["current_mode"])
        if accepted and device.status == DeviceStatus.offline:
            device.status = DeviceStatus.online

    def _take_status(self, device_id: str, session_id: str, message: dict) -> None:
        state = message.get("state") or {}
        self.state.update_device(device_id, state)
        for notice in message.get("notices") or []:
            kind = notice.get("kind")
            if kind == "migration":
                self.state.add_migration(device_id, notice)
                log.info("%s migration %s -> %s %s", device_id, notice.get("from_mode"),
                         notice.get("to_mode"),
                         f"succeeded, now {notice.get('to_mode')}" if notice.get("success") else
                         f"failed ({notice.get('reason')}), still {notice.get('from_mode')}")
            elif kind == "fallback":
                self.state.add_fallback(device_id, session_id, notice)
                log.warning("%s fell back to %s (%s, %s)", device_id, notice.get("to_mode"),
                            notice.get("fallback_type"), notice.get("reason"))

    # ----------------------------------------------------------------- commands

    async def _send_commands(self, device_id: str, session, channel) -> None:
        """Commands arriving from the cloud go down this meter's own session."""
        queue = self.state.queue_for(device_id)
        while True:
            command = await queue.get()
            try:
                await session.send(channel, {"type": COMMAND, **command})
                log.info("sent %s to %s", command.get("command"), device_id)
            except Exception as exc:
                log.warning("could not send %s to %s: %s", command.get("command"), device_id, exc)
                return
