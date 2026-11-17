"""One meter's link to the gateway: connect, handshake, send readings, renew, migrate, fall back.

Migration and fallback are always a new session in a different mode, never a change inside
a live session. The new session has to come up before the old one is closed, so a failed
migration costs nothing: the meter is still talking on the session it had.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass, field
from datetime import timedelta

from pqc_common.crypto import Identity
from pqc_common.models import CryptoMode, DeviceStatus, FallbackType, Reading, mode_rank, modes_up_to, uses_kem
from pqc_common.protocol import (
    Channel,
    ChannelClosed,
    FrameReader,
    HandshakeFailed,
    ProtocolError,
    Reason,
    RecordError,
    SecureSession,
    TcpChannel,
    client_handshake,
    finish_rekey,
    start_rekey,
)
from pqc_common.protocol.messages import (
    COMMAND,
    COMMAND_ACK,
    CONFIRM,
    DEVICE_STATUS,
    GOODBYE,
    HEARTBEAT,
    READINGS,
    REKEY_CONFIRM,
)
from pqc_common.timeutil import now

from edge.config import EdgeConfig
from edge.meter import Meter

# Reasons that mean "the gateway will not accept this, do not bother retrying classical".
_POLICY_REFUSALS = {
    Reason.CLASSICAL_NOT_ALLOWED,
    Reason.POLICY_REQUIRES_PQ,
    Reason.POLICY_REJECTED_MODE,
    Reason.CERTIFICATE_INVALID,
}


class LinkDown(Exception):
    """The socket could not be opened or died outside a handshake."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason


@dataclass
class Connection:
    channel: Channel
    session: SecureSession
    reader: FrameReader
    mode: CryptoMode
    policy: dict = field(default_factory=dict)
    notices: list[dict] = field(default_factory=list)  # fallback or migration news for the gateway


class MeterLink:
    def __init__(
        self,
        meter: Meter,
        config: EdgeConfig,
        identity: Identity,
        command_handler,
        logger: logging.Logger | None = None,
    ) -> None:
        self.meter = meter
        self.config = config
        self.identity = identity
        self._handle_command = command_handler
        self.log = logger or logging.getLogger(f"edge.link.{meter.device_id}")
        self._policy: dict = {}  # last policy the gateway told us about
        self._stopping = False

    # ------------------------------------------------------------------ lifecycle

    async def run(self) -> None:
        delay = self.config.reconnect_delay
        while not self._stopping:
            await self.meter.wait_until_running()
            if self.meter.outage:
                self._go_offline(Reason.SIMULATED_OUTAGE)
                await asyncio.sleep(0.5)
                continue
            try:
                connection = await self._open_with_fallback(self.meter.effective_target())
            except (HandshakeFailed, LinkDown) as failure:
                reason = getattr(failure, "reason", Reason.LINK_DOWN)
                self._go_offline(reason)
                self.log.warning("%s cannot open a session (%s), retrying in %.1fs",
                                 self.meter.device_id, reason, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 1.5, self.config.reconnect_delay_max)
                continue
            delay = self.config.reconnect_delay
            await self._serve(connection)

    async def stop(self) -> None:
        self._stopping = True

    def _go_offline(self, reason: str) -> None:
        self.meter.link_up = False
        self.meter.status = DeviceStatus.offline
        self.meter.session_id = None
        self.meter.next_renewal_at = None
        self.meter.last_reason = reason

    # ---------------------------------------------------------------- connecting

    async def _attempt(self, mode: CryptoMode) -> Connection:
        """One connection attempt in one mode. Raises LinkDown or HandshakeFailed."""
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(self.config.gateway_host, self.config.gateway_port),
                self.config.handshake_timeout,
            )
        except (OSError, asyncio.TimeoutError) as exc:
            raise LinkDown(Reason.LINK_DOWN, str(exc)) from exc

        channel = TcpChannel(reader, writer, peer=self.config.gateway_name)
        injected = self.meter.take_kem_failure() if uses_kem(mode) else None
        self.log.info("%s attempting a %s handshake", self.meter.device_id, mode.value)
        try:
            outcome = await asyncio.wait_for(
                client_handshake(
                    channel,
                    self.identity,
                    client_id=self.meter.device_id,
                    firmware_version=self.meter.firmware_version,
                    target_mode=mode,
                    modes_offered=modes_up_to(mode),
                    server_name=self.config.gateway_name,
                    fail_kem_reason=injected,
                    timeout=self.config.handshake_timeout,
                ),
                self.config.handshake_timeout * 3,
            )
        except asyncio.TimeoutError as exc:
            await channel.close()
            self.log.warning("%s %s handshake failed (%s)", self.meter.device_id, mode.value, Reason.TIMEOUT)
            raise HandshakeFailed(Reason.TIMEOUT, peer_id=self.config.gateway_name,
                                  modes_offered=modes_up_to(mode)) from exc
        except (HandshakeFailed, ProtocolError, ChannelClosed) as exc:
            await channel.close()
            self.log.warning("%s %s handshake failed (%s)", self.meter.device_id, mode.value,
                             getattr(exc, "reason", None) or type(exc).__name__)
            raise

        self._policy = outcome.policy or self._policy
        self.log.info("%s session up in %s mode (session %s)", self.meter.device_id,
                      outcome.mode_agreed.value, outcome.session_id[:8])
        return Connection(
            channel=channel,
            session=outcome.session,
            reader=FrameReader(channel),
            mode=outcome.mode_agreed,
            policy=outcome.policy,
        )

    def _fallback_allowed(self, failure: HandshakeFailed) -> bool:
        if failure.reason in _POLICY_REFUSALS:
            return False
        return bool(self._policy.get("allow_classical_fallback", True))

    async def _open_with_fallback(self, target: CryptoMode) -> Connection:
        """Open a session, dropping to classical if ML-KEM will not start and policy allows it."""
        injected_reason = self.meter.fail_next_kem
        try:
            return await self._attempt(target)
        except HandshakeFailed as failure:
            if target == CryptoMode.classical or not self._fallback_allowed(failure):
                raise
            self.log.warning("%s falling back from %s to classical (%s)",
                             self.meter.device_id, target.value, failure.reason)
            connection = await self._attempt(CryptoMode.classical)
            kind = FallbackType.simulated if injected_reason else FallbackType.automatic
            connection.notices.append(
                {
                    "kind": "fallback",
                    "fallback_type": kind.value,
                    "from_mode": target.value,
                    "to_mode": CryptoMode.classical.value,
                    "reason": failure.reason,
                }
            )
            self.meter.target_mode = CryptoMode.classical  # do not spin on a mode that just failed
            self.meter.last_reason = failure.reason
            return connection

    async def _close(self, connection: Connection, reason: str) -> None:
        try:
            await connection.session.send(connection.channel, {"type": GOODBYE, "reason": reason})
        except Exception:
            pass
        await connection.reader.aclose()
        await connection.channel.close()

    # ------------------------------------------------------------------- serving

    async def _serve(self, connection: Connection) -> None:
        meter = self.meter
        meter.link_up = True
        meter.current_mode = connection.mode
        meter.status = DeviceStatus.online
        meter.session_id = connection.session.session_id
        meter.next_renewal_at = now() + timedelta(seconds=self.config.renewal_seconds)
        meter.last_reason = None

        await self._send_status(connection, drain_notices=True)
        next_send = asyncio.get_running_loop().time() + self.config.reading_interval
        last_activity = asyncio.get_running_loop().time()

        try:
            while True:
                loop_now = asyncio.get_running_loop().time()
                if self._stopping or not meter.running:
                    await self._close(connection, Reason.METER_STOPPED)
                    self._go_offline(Reason.METER_STOPPED)
                    return
                if meter.outage:
                    await self._close(connection, Reason.SIMULATED_OUTAGE)
                    self._go_offline(Reason.SIMULATED_OUTAGE)
                    return
                if meter.effective_target() != connection.mode:
                    connection = await self._migrate(connection, meter.effective_target())
                    next_send = asyncio.get_running_loop().time() + self.config.reading_interval
                    continue
                if meter.next_renewal_at and now() >= meter.next_renewal_at:
                    await self._renew(connection)

                timeout = max(0.0, next_send - loop_now)
                frame = await connection.reader.next(timeout)
                if frame is not None:
                    await self._dispatch(connection, connection.session.unpack(frame))
                    continue

                sent = await self._send_readings(connection)
                next_send += self.config.reading_interval
                if sent:
                    last_activity = asyncio.get_running_loop().time()
                elif asyncio.get_running_loop().time() - last_activity >= self.config.heartbeat_seconds:
                    await connection.session.send(connection.channel, {"type": HEARTBEAT})
                    last_activity = asyncio.get_running_loop().time()
        except (ChannelClosed, ProtocolError, RecordError, OSError) as exc:
            reason = Reason.RECORD_AUTHENTICATION_FAILED if isinstance(exc, RecordError) else Reason.LINK_DOWN
            self.log.warning("%s session ended: %s", meter.device_id, exc)
            await connection.reader.aclose()
            await connection.channel.close()
            self._go_offline(reason)
        except asyncio.CancelledError:
            # Shutting down. Drop the socket without trying to say goodbye on it.
            with contextlib.suppress(Exception):
                await connection.reader.aclose()
            with contextlib.suppress(Exception):
                await connection.channel.close()
            self._go_offline(Reason.METER_STOPPED)
            raise

    # -------------------------------------------------------------------- sending

    async def _send_readings(self, connection: Connection) -> bool:
        """Buffered readings first, oldest first, then this second's live reading."""
        meter = self.meter
        records: list[Reading] = meter.buffer.take(self.config.catchup_per_second)
        records.extend(meter.drain_outbound())
        if not records:
            return False
        payload = {
            "type": READINGS,
            "records": [r.to_dict() for r in records],
            "buffer_held": len(meter.buffer),
            "current_mode": connection.mode.value,
        }
        try:
            await connection.session.send(connection.channel, payload)
        except Exception:
            meter.requeue(records)  # nothing is lost: it goes back in the buffer
            raise
        meter.readings_sent += len(records)
        meter.delayed_sent += sum(1 for r in records if r.delayed)
        return True

    async def _send_status(self, connection: Connection, *, drain_notices: bool = False) -> None:
        payload = {"type": DEVICE_STATUS, "state": self.meter.state().to_dict()}
        if drain_notices and connection.notices:
            payload["notices"] = connection.notices
            connection.notices = []
        await connection.session.send(connection.channel, payload)

    # ------------------------------------------------------------------ migration

    async def _migrate(self, connection: Connection, target: CryptoMode) -> Connection:
        """Open a session in the new mode, and only then close the old one."""
        meter = self.meter
        from_mode = connection.mode
        rollback = mode_rank(target) < mode_rank(from_mode)
        injected = meter.fail_next_kem  # the simulate control, before _attempt consumes it
        meter.status = DeviceStatus.migrating
        await self._send_status(connection)
        self.log.info("%s migrating %s -> %s", meter.device_id, from_mode.value, target.value)

        try:
            fresh = await self._attempt(target)
        except (HandshakeFailed, LinkDown) as failure:
            reason = getattr(failure, "reason", Reason.LINK_DOWN)
            meter.status = DeviceStatus.online
            meter.target_mode = from_mode  # stay where we are instead of retrying every second
            meter.last_reason = reason
            connection.notices.append(
                {
                    "kind": "migration",
                    "from_mode": from_mode.value,
                    "to_mode": target.value,
                    "success": False,
                    "reason": reason,
                }
            )
            # ML-KEM would not start and the meter carries on classical: that is a fallback,
            # and the dashboard has to see it as one, with the reason that caused it.
            if uses_kem(target) and from_mode == CryptoMode.classical and reason not in _POLICY_REFUSALS:
                connection.notices.append(
                    {
                        "kind": "fallback",
                        "fallback_type": (FallbackType.simulated if injected else FallbackType.automatic).value,
                        "from_mode": target.value,
                        "to_mode": CryptoMode.classical.value,
                        "reason": reason,
                    }
                )
            self.log.warning("%s migration to %s failed (%s), staying on %s",
                             meter.device_id, target.value, reason, from_mode.value)
            await self._send_status(connection, drain_notices=True)
            return connection

        await self._close(connection, Reason.MIGRATION)
        fresh.notices.append(
            {
                "kind": "migration",
                "from_mode": from_mode.value,
                "to_mode": target.value,
                "success": True,
                "reason": None,
            }
        )
        if rollback:
            # An operator pushed this meter back down the ladder. The dashboard must see why.
            fresh.notices.append(
                {
                    "kind": "fallback",
                    "fallback_type": FallbackType.deliberate_rollback.value,
                    "from_mode": from_mode.value,
                    "to_mode": target.value,
                    "reason": Reason.OPERATOR_ROLLBACK,
                }
            )
        meter.current_mode = target
        meter.status = DeviceStatus.online
        meter.session_id = fresh.session.session_id
        meter.next_renewal_at = now() + timedelta(seconds=self.config.renewal_seconds)
        await self._send_status(fresh, drain_notices=True)
        return fresh

    # -------------------------------------------------------------------- renewal

    async def _renew(self, connection: Connection) -> None:
        """Fresh key exchange on the same connection. Old keys are dropped on both sides."""
        payload, pending = start_rekey(connection.session)
        payload["trigger"], self.meter.renewal_trigger = self.meter.renewal_trigger, "scheduled"
        await connection.session.send(connection.channel, payload)
        deadline = asyncio.get_running_loop().time() + self.config.handshake_timeout
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise ProtocolError("key renewal timed out")
            frame = await connection.reader.next(remaining)
            if frame is None:
                continue
            message = connection.session.unpack(frame)
            if message.get("type") == REKEY_CONFIRM:
                finish_rekey(connection.session, pending, message)
                self.meter.next_renewal_at = now() + timedelta(seconds=self.config.renewal_seconds)
                self.log.info("%s renewed its session keys (renewal %d)",
                              self.meter.device_id, connection.session.renewals)
                # Tell the gateway when the next renewal is due, so the dashboard's timer resets.
                await self._send_status(connection)
                return
            await self._dispatch(connection, message)

    # ------------------------------------------------------------------ dispatch

    async def _dispatch(self, connection: Connection, message: dict) -> None:
        kind = message.get("type")
        if kind == COMMAND:
            result = await self._handle_command(
                message.get("target", self.meter.device_id),
                str(message.get("command", "")),
                message.get("params", {}) or {},
                "cloud",
            )
            await connection.session.send(
                connection.channel,
                {"type": COMMAND_ACK, "command_id": message.get("command_id"), **result},
            )
        elif kind == GOODBYE:
            raise ChannelClosed(f"gateway closed the session: {message.get('reason')}")
        elif kind in (HEARTBEAT, CONFIRM):
            return
        else:
            self.log.debug("%s ignored a %s record", self.meter.device_id, kind)
