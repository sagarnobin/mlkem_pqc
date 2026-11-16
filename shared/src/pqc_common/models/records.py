"""The payloads that travel up the chain: readings, device state and events.

Field names match the Supabase columns the backend already models, so the cloud can
insert a batch without renaming anything. Two live fields have no column yet and are
marked below; see docs/gateway-cloud-contract.md.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from pqc_common.models.enums import CryptoMode, DeviceStatus, FallbackType, RenewalTrigger
from pqc_common.timeutil import iso, iso_second, parse_iso

VALUE_MIN = 200.0
VALUE_MAX = 300.0


@dataclass(frozen=True)
class Reading:
    """One meter, one second. The unique key is (sensor_id, timestamp)."""

    sensor_id: str
    timestamp: datetime
    value: float
    delayed: bool = False

    def to_dict(self) -> dict:
        return {
            "sensor_id": self.sensor_id,
            "timestamp": iso_second(self.timestamp),
            "value": self.value,
            "delayed": self.delayed,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Reading":
        return cls(
            sensor_id=data["sensor_id"],
            timestamp=parse_iso(data["timestamp"]),
            value=float(data["value"]),
            delayed=bool(data.get("delayed", False)),
        )


@dataclass
class DeviceState:
    """What the dashboard shows for one meter."""

    device_id: str
    display_name: str | None
    firmware_version: str
    status: DeviceStatus
    current_mode: CryptoMode
    target_mode: CryptoMode
    ml_kem_capable: bool = True
    buffer_held: int = 0  # live only: no column in the devices table yet
    next_renewal_at: datetime | None = None  # live only: derive from key_renewals for history
    session_id: str | None = None
    last_reading_at: datetime | None = None

    def to_dict(self) -> dict:
        return {
            "device_id": self.device_id,
            "display_name": self.display_name,
            "firmware_version": self.firmware_version,
            "status": DeviceStatus(self.status).value,
            "current_mode": CryptoMode(self.current_mode).value,
            "target_mode": CryptoMode(self.target_mode).value,
            "ml_kem_capable": self.ml_kem_capable,
            "buffer_held": self.buffer_held,
            "next_renewal_at": iso(self.next_renewal_at) if self.next_renewal_at else None,
            "session_id": self.session_id,
            "last_reading_at": iso(self.last_reading_at) if self.last_reading_at else None,
        }


def _event_id() -> str:
    return str(uuid.uuid4())


@dataclass
class SessionRecord:
    """A row for the sessions table. participant_a is a meter ID or GATEWAY."""

    session_id: str
    participant_a: str
    participant_b: str
    mode: CryptoMode
    started_at: datetime
    ended_at: datetime | None = None
    end_reason: str | None = None

    def to_dict(self) -> dict:
        return {
            "session_id": self.session_id,
            "participant_a": self.participant_a,
            "participant_b": self.participant_b,
            "mode": CryptoMode(self.mode).value,
            "started_at": iso(self.started_at),
            "ended_at": iso(self.ended_at) if self.ended_at else None,
            "end_reason": self.end_reason,
        }


@dataclass
class HandshakeEventRecord:
    session_id: str
    device_id: str | None
    modes_offered: list[str]
    mode_agreed: CryptoMode
    success: bool
    occurred_at: datetime
    failure_reason: str | None = None
    event_id: str = field(default_factory=_event_id)

    def to_dict(self) -> dict:
        return {
            "event_id": self.event_id,
            "session_id": self.session_id,
            "device_id": self.device_id,
            "modes_offered": list(self.modes_offered),
            "mode_agreed": CryptoMode(self.mode_agreed).value,
            "success": self.success,
            "failure_reason": self.failure_reason,
            "occurred_at": iso(self.occurred_at),
        }


@dataclass
class MigrationEventRecord:
    device_id: str
    from_mode: CryptoMode
    to_mode: CryptoMode
    success: bool
    occurred_at: datetime
    failure_reason: str | None = None
    event_id: str = field(default_factory=_event_id)

    @property
    def resulting_mode(self) -> CryptoMode:
        """Where the meter is after the attempt. A failed migration leaves it where it was."""
        return CryptoMode(self.to_mode if self.success else self.from_mode)

    def to_dict(self) -> dict:
        return {
            "event_id": self.event_id,
            "device_id": self.device_id,
            "from_mode": CryptoMode(self.from_mode).value,
            "to_mode": CryptoMode(self.to_mode).value,
            "resulting_mode": self.resulting_mode.value,  # live only: no column, derive from success
            "success": self.success,
            "failure_reason": self.failure_reason,
            "occurred_at": iso(self.occurred_at),
        }


@dataclass
class FallbackEventRecord:
    device_id: str | None
    session_id: str
    fallback_type: FallbackType
    occurred_at: datetime
    reason: str | None = None  # live only: reason code, no column in fallback_events yet
    event_id: str = field(default_factory=_event_id)

    def to_dict(self) -> dict:
        return {
            "event_id": self.event_id,
            "device_id": self.device_id,
            "session_id": self.session_id,
            "fallback_type": FallbackType(self.fallback_type).value,
            "reason": self.reason,
            "occurred_at": iso(self.occurred_at),
            "alert_acknowledged": False,
        }


@dataclass
class KeyRenewalRecord:
    session_id: str
    renewed_at: datetime
    triggered_by: RenewalTrigger = RenewalTrigger.scheduled
    renewal_id: str = field(default_factory=_event_id)

    def to_dict(self) -> dict:
        return {
            "renewal_id": self.renewal_id,
            "session_id": self.session_id,
            "renewed_at": iso(self.renewed_at),
            "triggered_by": RenewalTrigger(self.triggered_by).value,
        }
