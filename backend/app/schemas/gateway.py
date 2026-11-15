import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.db.enums import CryptoMode, DeviceStatus, FallbackType, RenewalTrigger


class GatewayPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    @field_validator("*", mode="after")
    @classmethod
    def require_aware_datetimes(cls, value):
        if isinstance(value, datetime) and value.utcoffset() is None:
            raise ValueError("timestamps must include a timezone")
        return value


class GatewayReading(GatewayPayload):
    sensor_id: str = Field(min_length=1, max_length=128)
    timestamp: datetime
    value: float = Field(ge=200, le=300)
    delayed: bool = False


class GatewayDevice(GatewayPayload):
    device_id: str = Field(min_length=1, max_length=128)
    display_name: str | None = None
    firmware_version: str
    status: DeviceStatus
    current_mode: CryptoMode
    target_mode: CryptoMode
    ml_kem_capable: bool = True
    buffer_held: int = Field(default=0, ge=0)
    next_renewal_at: datetime | None = None
    session_id: uuid.UUID | None = None
    last_reading_at: datetime | None = None


class GatewaySession(GatewayPayload):
    session_id: uuid.UUID
    participant_a: str
    participant_b: str
    mode: CryptoMode
    started_at: datetime
    ended_at: datetime | None = None
    end_reason: str | None = None


class GatewayHandshakeEvent(GatewayPayload):
    event_id: uuid.UUID
    session_id: uuid.UUID
    device_id: str | None = None
    modes_offered: list[str]
    mode_agreed: CryptoMode
    success: bool
    failure_reason: str | None = None
    occurred_at: datetime


class GatewayMigrationEvent(GatewayPayload):
    event_id: uuid.UUID
    device_id: str
    from_mode: CryptoMode
    to_mode: CryptoMode
    success: bool
    failure_reason: str | None = None
    occurred_at: datetime


class GatewayFallbackEvent(GatewayPayload):
    event_id: uuid.UUID
    device_id: str | None = None
    session_id: uuid.UUID
    fallback_type: FallbackType
    reason: str | None = None
    occurred_at: datetime
    alert_acknowledged: bool = False


class GatewayKeyRenewal(GatewayPayload):
    renewal_id: uuid.UUID
    session_id: uuid.UUID
    renewed_at: datetime
    triggered_by: RenewalTrigger


class GatewayBatch(GatewayPayload):
    type: Literal["batch"]
    protocol_version: Literal[1]
    batch_id: uuid.UUID
    sequence: int = Field(ge=0)
    gateway_id: str = Field(min_length=1, max_length=128)
    sent_at: datetime
    replayed: bool = False
    gateway_buffer_held: int = Field(default=0, ge=0)
    rejected_readings: int = Field(default=0, ge=0)
    readings: list[GatewayReading] = Field(default_factory=list)
    devices: list[GatewayDevice] = Field(default_factory=list)
    sessions: list[GatewaySession] = Field(default_factory=list)
    handshake_events: list[GatewayHandshakeEvent] = Field(default_factory=list)
    migration_events: list[GatewayMigrationEvent] = Field(default_factory=list)
    fallback_events: list[GatewayFallbackEvent] = Field(default_factory=list)
    key_renewals: list[GatewayKeyRenewal] = Field(default_factory=list)


class GatewayCommandIn(GatewayPayload):
    target: str
    command: Literal[
        "request_migration",
        "renew_keys",
        "start",
        "stop",
        "force_legacy",
        "simulate_outage",
        "simulate_mlkem_failure",
    ]
    params: dict = Field(default_factory=dict)


class GatewayPolicyIn(GatewayPayload):
    model_config = ConfigDict(extra="forbid")

    allow_classical_fallback: bool | None = None
    allow_classical_only_meters: bool | None = None
    min_required_mode: CryptoMode | None = None
    set_by: str = Field(default="dashboard", min_length=1, max_length=128)
