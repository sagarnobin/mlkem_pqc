"""Everything the gateway knows: the fleet view, the pending batch, and the command queues.

The gateway is the only place where all 15 sessions are visible at once. It collects
readings and events for one second, hands them over as a batch, and starts collecting again.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime

from pqc_common.models import (
    Batch,
    CryptoMode,
    DeviceState,
    DeviceStatus,
    FallbackEventRecord,
    FallbackType,
    HandshakeEventRecord,
    KeyRenewalRecord,
    MigrationEventRecord,
    Reading,
    RenewalTrigger,
    SessionRecord,
)
from pqc_common.protocol.messages import ALL_COMMANDS
from pqc_common.timeutil import now, parse_iso

from gateway.config import GatewayConfig
from gateway.policy import Policy
from gateway.validation import SeenTimestamps

log = logging.getLogger("gateway.state")


class GatewayState:
    def __init__(self, config: GatewayConfig) -> None:
        self.config = config
        self.policy = Policy()
        self.devices: dict[str, DeviceState] = {}
        self.last_mode: dict[str, CryptoMode] = {}  # for the no-fallback policy check
        self.seen: dict[str, SeenTimestamps] = {}
        self.commands: dict[str, asyncio.Queue] = {}
        self.connected: set[str] = set()

        self._readings: list[Reading] = []
        self._sessions: list[SessionRecord] = []
        self._session_started: dict[str, datetime] = {}  # so a close keeps the real start time
        self._handshakes: list[HandshakeEventRecord] = []
        self._migrations: list[MigrationEventRecord] = []
        self._fallbacks: list[FallbackEventRecord] = []
        self._renewals: list[KeyRenewalRecord] = []
        self.rejected = 0
        self.rejected_reasons: dict[str, int] = {}

    # ------------------------------------------------------------------ devices

    def device(self, device_id: str) -> DeviceState:
        state = self.devices.get(device_id)
        if state is None:
            state = DeviceState(
                device_id=device_id,
                display_name=None,
                firmware_version="unknown",
                status=DeviceStatus.offline,
                current_mode=CryptoMode.classical,
                target_mode=CryptoMode.classical,
            )
            self.devices[device_id] = state
        return state

    def update_device(self, device_id: str, payload: dict) -> None:
        """Apply the state a meter reported about itself."""
        state = self.device(device_id)
        for field_name in ("display_name", "firmware_version", "session_id"):
            if payload.get(field_name) is not None:
                setattr(state, field_name, payload[field_name])
        if payload.get("status"):
            state.status = DeviceStatus(payload["status"])
        if payload.get("current_mode"):
            state.current_mode = CryptoMode(payload["current_mode"])
            self.last_mode[device_id] = state.current_mode
        if payload.get("target_mode"):
            state.target_mode = CryptoMode(payload["target_mode"])
        if "ml_kem_capable" in payload:
            state.ml_kem_capable = bool(payload["ml_kem_capable"])
        if "buffer_held" in payload:
            state.buffer_held = int(payload["buffer_held"] or 0)
        if payload.get("next_renewal_at"):
            state.next_renewal_at = parse_iso(payload["next_renewal_at"])
        if payload.get("last_reading_at"):
            state.last_reading_at = parse_iso(payload["last_reading_at"])

    def mark_offline(self, device_id: str) -> None:
        state = self.device(device_id)
        state.status = DeviceStatus.offline
        state.session_id = None
        state.next_renewal_at = None
        self.connected.discard(device_id)

    def seen_for(self, device_id: str) -> SeenTimestamps:
        if device_id not in self.seen:
            self.seen[device_id] = SeenTimestamps(self.config.dedupe_window)
        return self.seen[device_id]

    # ----------------------------------------------------------------- readings

    def add_reading(self, reading: Reading) -> None:
        self._readings.append(reading)
        state = self.device(reading.sensor_id)
        state.last_reading_at = reading.timestamp

    def reject_reading(self, device_id: str, reason: str) -> None:
        self.rejected += 1
        self.rejected_reasons[reason] = self.rejected_reasons.get(reason, 0) + 1
        log.warning("rejected a reading from %s: %s", device_id, reason)

    # ------------------------------------------------------------------- events

    def open_session(self, device_id: str | None, session_id: str, mode: CryptoMode, started_at: datetime) -> None:
        self._session_started[session_id] = started_at
        self._sessions.append(
            SessionRecord(
                session_id=session_id,
                participant_a=device_id or "UNKNOWN",
                participant_b=self.config.gateway_id,
                mode=mode,
                started_at=started_at,
            )
        )

    def close_session(self, device_id: str | None, session_id: str, mode: CryptoMode, reason: str) -> None:
        # The closing row repeats started_at, so the cloud can upsert on session_id without
        # losing when the session actually began.
        started_at = self._session_started.pop(session_id, now())
        self._sessions.append(
            SessionRecord(
                session_id=session_id,
                participant_a=device_id or "UNKNOWN",
                participant_b=self.config.gateway_id,
                mode=mode,
                started_at=started_at,
                ended_at=now(),
                end_reason=reason,
            )
        )

    def open_cloud_session(self, session_id: str, mode: CryptoMode, started_at: datetime) -> None:
        """The gateway's own session toward FastAPI. No meter sits behind this one."""
        self._session_started[session_id] = started_at
        self._sessions.append(
            SessionRecord(
                session_id=session_id,
                participant_a=self.config.gateway_id,
                participant_b=self.config.cloud_name,
                mode=mode,
                started_at=started_at,
            )
        )

    def close_cloud_session(self, session_id: str, mode: CryptoMode, reason: str) -> None:
        """The link to FastAPI ended. The row waits in a buffered batch until the link is back."""
        started_at = self._session_started.pop(session_id, now())
        self._sessions.append(
            SessionRecord(
                session_id=session_id,
                participant_a=self.config.gateway_id,
                participant_b=self.config.cloud_name,
                mode=mode,
                started_at=started_at,
                ended_at=now(),
                end_reason=reason,
            )
        )

    def add_handshake(
        self,
        *,
        session_id: str,
        device_id: str | None,
        modes_offered: list[str],
        mode_agreed: CryptoMode,
        success: bool,
        failure_reason: str | None = None,
    ) -> None:
        self._handshakes.append(
            HandshakeEventRecord(
                session_id=session_id,
                device_id=device_id,
                modes_offered=modes_offered,
                mode_agreed=mode_agreed,
                success=success,
                failure_reason=failure_reason,
                occurred_at=now(),
            )
        )

    def add_migration(self, device_id: str, notice: dict) -> None:
        self._migrations.append(
            MigrationEventRecord(
                device_id=device_id,
                from_mode=CryptoMode(notice["from_mode"]),
                to_mode=CryptoMode(notice["to_mode"]),
                success=bool(notice.get("success")),
                failure_reason=notice.get("reason"),
                occurred_at=now(),
            )
        )

    def add_fallback(self, device_id: str, session_id: str, notice: dict) -> None:
        self._fallbacks.append(
            FallbackEventRecord(
                device_id=device_id,
                session_id=session_id,
                fallback_type=FallbackType(notice.get("fallback_type", FallbackType.automatic.value)),
                reason=notice.get("reason"),
                occurred_at=now(),
            )
        )

    def add_renewal(self, session_id: str, trigger: RenewalTrigger = RenewalTrigger.scheduled) -> None:
        self._renewals.append(KeyRenewalRecord(session_id=session_id, renewed_at=now(), triggered_by=trigger))

    # ------------------------------------------------------------------ batching

    def build_batch(self, sequence: int) -> Batch:
        """Take everything collected since the last call and group it into one batch."""
        batch = Batch(
            gateway_id=self.config.gateway_id,
            sequence=sequence,
            readings=self._readings,
            devices=[state for state in self.devices.values()],
            sessions=self._one_row_per_session(self._sessions),
            handshake_events=self._handshakes,
            migration_events=self._migrations,
            fallback_events=self._fallbacks,
            key_renewals=self._renewals,
            rejected_readings=self.rejected,
        )
        self._readings, self._sessions, self._handshakes = [], [], []
        self._migrations, self._fallbacks, self._renewals = [], [], []
        self.rejected = 0
        return batch

    @staticmethod
    def _one_row_per_session(rows: list[SessionRecord]) -> list[SessionRecord]:
        """Keep the newest row of each session.

        A session that opens and closes inside the same second, which is what a failed
        handshake is, would otherwise sit in the batch twice. The cloud upserts on
        session_id, and one statement cannot write the same row twice, so the whole batch
        would be refused. The closing row repeats started_at, so nothing is lost by
        dropping the opening one.
        """
        newest: dict[str, SessionRecord] = {}
        for row in rows:
            newest[row.session_id] = row
        return list(newest.values())

    def restore(self, batch: Batch) -> None:
        """Put an unsent batch's events back, so nothing is lost if the uplink buffer is full."""
        self._readings = batch.readings + self._readings
        self._sessions = batch.sessions + self._sessions
        self._handshakes = batch.handshake_events + self._handshakes
        self._migrations = batch.migration_events + self._migrations
        self._fallbacks = batch.fallback_events + self._fallbacks
        self._renewals = batch.key_renewals + self._renewals

    # ------------------------------------------------------------------ commands

    def queue_for(self, device_id: str) -> asyncio.Queue:
        if device_id not in self.commands:
            self.commands[device_id] = asyncio.Queue()
        return self.commands[device_id]

    def queue_command(self, target: str, command: str, params: dict) -> dict:
        """Put a command on its way down to one meter, or to every meter."""
        if command not in ALL_COMMANDS:
            return {"ok": False, "detail": f"{command!r} is not a known command"}
        command_id = str(uuid.uuid4())
        targets = list(self.devices) if target in ("all", "ALL", "*") else [target]
        if not targets:
            return {"ok": False, "detail": "no meters are known yet"}
        for device_id in targets:
            self.queue_for(device_id).put_nowait(
                {"command_id": command_id, "target": device_id, "command": command, "params": params}
            )
        return {"ok": True, "command_id": command_id, "detail": f"{command} queued for {len(targets)} meter(s)"}

    # --------------------------------------------------------------------- view

    def summary(self) -> str:
        online = sum(1 for d in self.devices.values() if d.status == DeviceStatus.online)
        by_mode: dict[str, int] = {}
        for device in self.devices.values():
            by_mode[device.current_mode.value] = by_mode.get(device.current_mode.value, 0) + 1
        modes = " ".join(f"{k}={v}" for k, v in sorted(by_mode.items()))
        buffered = sum(d.buffer_held for d in self.devices.values())
        return f"{online}/{len(self.devices)} online, {modes}, meter buffers hold {buffered}"
