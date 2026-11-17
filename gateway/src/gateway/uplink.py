"""The single session to FastAPI, and the only way commands come back down.

The gateway dials out and keeps the connection, because a real gateway sits behind a
firewall and cannot be called from outside. Commands travel back down that same socket.

When the cloud is unreachable the gateway keeps accepting meter data and buffers the
batches: 900 of them by default, which is 15 minutes, dropping the oldest when full. The
last policy it was told stays in force throughout.
"""
from __future__ import annotations

import asyncio
import logging
from collections import deque

import websockets

from pqc_common.crypto import Identity
from pqc_common.models import Batch, CryptoMode, RenewalTrigger, modes_up_to
from pqc_common.protocol import (
    ChannelClosed,
    FrameReader,
    HandshakeFailed,
    ProtocolError,
    Reason,
    RecordError,
    SecureSession,
    WebSocketChannel,
    client_handshake,
    finish_rekey,
    start_rekey,
)
from pqc_common.protocol.handshake import RekeyPending
from pqc_common.protocol.messages import BATCH_ACK, COMMAND, GATEWAY_HELLO, POLICY, REKEY_CONFIRM
from pqc_common.timeutil import now

from gateway.config import GatewayConfig
from gateway.state import GatewayState

log = logging.getLogger("gateway.uplink")


class Uplink:
    def __init__(self, config: GatewayConfig, state: GatewayState, identity: Identity) -> None:
        self.config = config
        self.state = state
        self.identity = identity
        self.buffer: deque[Batch] = deque(maxlen=config.uplink_buffer_batches)
        self.connected = False
        self.dropped_batches = 0
        self._session: SecureSession | None = None
        self._channel: WebSocketChannel | None = None
        self._lock = asyncio.Lock()
        # The renewal waiting for the cloud's REKEY_CONFIRM, if one is in flight.
        self._rekey: tuple[RekeyPending, asyncio.Future[None]] | None = None
        self._tasks: set[asyncio.Task] = set()  # operator renewals, kept so they are not collected
        self.renewals = 0

    # ----------------------------------------------------------------- lifecycle

    async def run(self) -> None:
        delay = self.config.reconnect_delay
        while True:
            try:
                await self._connect_and_serve()
                delay = self.config.reconnect_delay
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("cloud link down (%s: %s), retrying in %.0fs",
                            type(exc).__name__, exc, delay)
            self.connected = False
            self._session, self._channel = None, None
            await asyncio.sleep(delay)
            delay = min(delay * 1.5, self.config.reconnect_delay_max)

    async def _connect_and_serve(self) -> None:
        log.info("dialling %s (%s)", self.config.cloud_url, self.config.uplink_mode)
        async with websockets.connect(self.config.cloud_url, max_size=16 * 1024 * 1024) as socket:
            channel = WebSocketChannel(socket, peer=self.config.cloud_name)
            session: SecureSession | None = None
            opened: tuple[str, CryptoMode] | None = None  # the session row to close when this ends

            if self.config.uplink_mode == "secure":
                target = CryptoMode(self.config.uplink_target_mode)
                outcome = await client_handshake(
                    channel,
                    self.identity,
                    client_id=self.config.gateway_id,
                    firmware_version="gateway-0.1.0",
                    target_mode=target,
                    modes_offered=modes_up_to(target),
                    server_name=self.config.cloud_name,
                    timeout=self.config.handshake_timeout,
                )
                session = outcome.session
                opened = (outcome.session_id, outcome.mode_agreed)
                self.state.open_cloud_session(outcome.session_id, outcome.mode_agreed, now())
                self.state.add_handshake(
                    session_id=outcome.session_id,
                    device_id=None,  # this session has no meter behind it
                    modes_offered=outcome.modes_offered,
                    mode_agreed=outcome.mode_agreed,
                    success=True,
                )
                log.info("cloud session up in %s mode", outcome.mode_agreed.value)

            end_reason = Reason.LINK_DOWN
            try:
                self._channel, self._session = channel, session
                self.connected = False
                await self._send(channel, session, {
                    "type": GATEWAY_HELLO,
                    "gateway_id": self.config.gateway_id,
                    "uplink_mode": self.config.uplink_mode,
                })
                if not await self._flush():
                    raise ChannelClosed("cloud link failed while replaying buffered batches")
                self.connected = True
                renewer = (
                    asyncio.create_task(self._renew_on_schedule(session))
                    if session is not None and self.config.uplink_renewal_seconds > 0
                    else None
                )
                try:
                    await self._receive(channel, session)
                finally:
                    if renewer is not None:
                        renewer.cancel()
            except asyncio.CancelledError:
                end_reason = Reason.GATEWAY_SHUTDOWN
                raise
            except RecordError:
                end_reason = Reason.RECORD_AUTHENTICATION_FAILED
                raise
            finally:
                # Every session that opened gets its closing row, as the meters' sessions do.
                # It travels in a buffered batch and reaches FastAPI once the link is back.
                if opened is not None:
                    self.state.close_cloud_session(*opened, end_reason)

    # -------------------------------------------------------------------- sending

    async def _send(self, channel, session: SecureSession | None, payload: dict) -> None:
        if session is None:
            await channel.send(payload)
        else:
            await session.send(channel, payload)

    async def submit(self, batch: Batch) -> None:
        """Called once a second by the batcher. Buffers the batch if the cloud is away."""
        async with self._lock:
            if not self.connected or self._channel is None:
                self._hold(batch)
                return
            try:
                await self._send(self._channel, self._session, batch.to_dict())
            except Exception as exc:
                log.warning("batch %d did not reach the cloud (%s), buffering it", batch.sequence, exc)
                self.connected = False
                self._hold(batch)

    def _hold(self, batch: Batch) -> None:
        if len(self.buffer) == self.buffer.maxlen:
            self.dropped_batches += 1  # oldest batch falls out of the deque
        batch.replayed = True
        batch.gateway_buffer_held = len(self.buffer) + 1
        self.buffer.append(batch)

    async def _flush(self) -> bool:
        """Send what piled up while the cloud was away, oldest first."""
        if not self.buffer:
            return True
        log.info("replaying %d buffered batch(es)", len(self.buffer))
        while self.buffer and self._channel is not None:
            batch = self.buffer[0]
            try:
                await self._send(self._channel, self._session, batch.to_dict())
            except Exception:
                return False  # stays in the buffer, next connection tries again
            self.buffer.popleft()
        return not self.buffer

    # -------------------------------------------------------------------- renewal

    async def _renew_on_schedule(self, session: SecureSession) -> None:
        """Renew this session's keys every uplink_renewal_seconds while it stays up."""
        while True:
            await asyncio.sleep(self.config.uplink_renewal_seconds)
            await self.renew_keys(RenewalTrigger.scheduled, session=session)

    async def renew_keys(
        self, trigger: RenewalTrigger, *, session: SecureSession | None = None
    ) -> bool:
        """Fresh key exchange with the cloud on the open session. Returns whether it worked.

        Batches wait on the lock meanwhile: a record sent under the old keys after the
        REKEY_INIT would not open once the cloud has switched to the new ones.
        """
        async with self._lock:
            current, channel = self._session, self._channel
            if current is None or channel is None or not self.connected:
                return False  # plain uplink, or the link is down: nothing to renew
            if session is not None and current is not session:
                return False  # the session this timer belonged to has already ended
            payload, pending = start_rekey(current)
            done: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            self._rekey = (pending, done)
            try:
                await current.send(channel, payload)
                await asyncio.wait_for(done, self.config.handshake_timeout)
            except Exception as exc:
                # The two sides may now disagree on the keys. Drop the link; the reconnect
                # runs a full handshake, which gives fresh keys anyway.
                log.warning("cloud key renewal failed (%s: %s), reconnecting", type(exc).__name__, exc)
                self.connected = False
                try:
                    await channel.close()
                except Exception:
                    pass  # already gone
                return False
            finally:
                self._rekey = None
        self.renewals += 1
        self.state.add_renewal(current.session_id, trigger)
        log.info("renewed the cloud session keys (%s, renewal %d)", trigger.value, current.renewals)
        return True

    def _renew_soon(self, trigger: RenewalTrigger) -> None:
        """Start a renewal without blocking the receive loop, which must read the CONFIRM."""
        task = asyncio.create_task(self.renew_keys(trigger))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # ------------------------------------------------------------------ receiving

    async def _receive(self, channel, session: SecureSession | None) -> None:
        frames = FrameReader(channel)
        try:
            while True:
                frame = await frames.next(None)
                if frame is None:
                    continue
                message = session.unpack(frame) if session is not None else frame
                kind = message.get("type")
                if kind == REKEY_CONFIRM and session is not None and self._rekey is not None:
                    # Switch keys before reading the next frame: the cloud sends under the new
                    # keys from here on.
                    pending, done = self._rekey
                    try:
                        finish_rekey(session, pending, message)
                    except Exception as exc:
                        if not done.done():
                            done.set_exception(exc)
                        raise
                    if not done.done():
                        done.set_result(None)
                elif kind == COMMAND:
                    if message.get("command") == "renew_keys" and session is not None:
                        # Renew the gateway's own session as well as the meters' sessions.
                        self._renew_soon(RenewalTrigger.operator)
                    result = self.state.queue_command(
                        str(message.get("target", "all")),
                        str(message.get("command", "")),
                        message.get("params", {}) or {},
                    )
                    log.info("command %s for %s: %s", message.get("command"),
                             message.get("target"), result["detail"])
                elif kind == POLICY:
                    changed = self.state.policy.update(message.get("policy", {}) or {},
                                                       set_by=str(message.get("set_by", "dashboard")))
                    log.info("policy updated by the cloud: %s", changed or "nothing changed")
                elif kind == BATCH_ACK:
                    continue
                else:
                    log.debug("cloud sent an unexpected %s", kind)
        except (ChannelClosed, ProtocolError, HandshakeFailed) as exc:
            raise ChannelClosed(str(exc)) from exc
        finally:
            await frames.aclose()
            self.connected = False
            if self._rekey is not None and not self._rekey[1].done():
                self._rekey[1].set_exception(ChannelClosed("cloud link closed during key renewal"))

    def status(self) -> str:
        return (
            f"cloud {'connected' if self.connected else 'disconnected'}, "
            f"{len(self.buffer)} batch(es) buffered"
            + (f", {self.dropped_batches} dropped" if self.dropped_batches else "")
        )


__all__ = ["Uplink"]
