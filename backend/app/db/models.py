"""SQLAlchemy models: one class per Supabase table, matching the real database."""
import uuid
from datetime import datetime
from enum import Enum

from sqlalchemy import Boolean, DateTime, Enum as SAEnum, ForeignKey, Integer, Numeric, Text, text
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.db.enums import CryptoMode, DeviceStatus, FallbackType, RenewalTrigger


def pg_enum(enum_cls: type[Enum], name: str) -> SAEnum:
    """Map a Python Enum to an existing Postgres enum type (never creates it)."""
    return SAEnum(enum_cls, name=name, create_type=False, values_callable=lambda e: [m.value for m in e])


class Base(DeclarativeBase):
    pass


class Device(Base):
    __tablename__ = "devices"

    device_id: Mapped[str] = mapped_column(Text, primary_key=True)
    display_name: Mapped[str | None] = mapped_column(Text)
    firmware_version: Mapped[str] = mapped_column(Text)
    status: Mapped[DeviceStatus] = mapped_column(
        pg_enum(DeviceStatus, "device_status"), server_default=text("'offline'")
    )
    current_mode: Mapped[CryptoMode] = mapped_column(
        pg_enum(CryptoMode, "crypto_mode"), server_default=text("'classical'")
    )
    target_mode: Mapped[CryptoMode] = mapped_column(
        pg_enum(CryptoMode, "crypto_mode"), server_default=text("'classical'")
    )
    ml_kem_capable: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    buffer_held: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    next_renewal_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    session_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    last_reading_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))


class Reading(Base):
    __tablename__ = "readings"

    sensor_id: Mapped[str] = mapped_column(Text, ForeignKey("devices.device_id"), primary_key=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    value: Mapped[float] = mapped_column(Numeric(asdecimal=False))  # watts, DB enforces 200-300
    delayed: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))


class Session(Base):
    __tablename__ = "sessions"

    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    participant_a: Mapped[str] = mapped_column(Text)  # meter ID or 'GATEWAY'
    participant_b: Mapped[str] = mapped_column(Text)  # 'GATEWAY' or 'FASTAPI'
    mode: Mapped[CryptoMode] = mapped_column(pg_enum(CryptoMode, "crypto_mode"))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    end_reason: Mapped[str | None] = mapped_column(Text)


class HandshakeEvent(Base):
    __tablename__ = "handshake_events"

    event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    session_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("sessions.session_id"))
    device_id: Mapped[str | None] = mapped_column(Text, ForeignKey("devices.device_id"))
    modes_offered: Mapped[list[str]] = mapped_column(ARRAY(Text))
    mode_agreed: Mapped[CryptoMode] = mapped_column(pg_enum(CryptoMode, "crypto_mode"))
    success: Mapped[bool] = mapped_column(Boolean)
    failure_reason: Mapped[str | None] = mapped_column(Text)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))


class MigrationEvent(Base):
    __tablename__ = "migration_events"

    event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    device_id: Mapped[str] = mapped_column(Text, ForeignKey("devices.device_id"))
    from_mode: Mapped[CryptoMode] = mapped_column(pg_enum(CryptoMode, "crypto_mode"))
    to_mode: Mapped[CryptoMode] = mapped_column(pg_enum(CryptoMode, "crypto_mode"))
    success: Mapped[bool] = mapped_column(Boolean)
    failure_reason: Mapped[str | None] = mapped_column(Text)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))


class FallbackEvent(Base):
    __tablename__ = "fallback_events"

    event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    device_id: Mapped[str | None] = mapped_column(Text, ForeignKey("devices.device_id"))
    session_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("sessions.session_id"))
    fallback_type: Mapped[FallbackType] = mapped_column(pg_enum(FallbackType, "fallback_type"))
    reason: Mapped[str | None] = mapped_column(Text)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))
    alert_acknowledged: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))


class KeyRenewal(Base):
    __tablename__ = "key_renewals"

    renewal_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    session_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("sessions.session_id"))
    renewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))
    triggered_by: Mapped[RenewalTrigger] = mapped_column(pg_enum(RenewalTrigger, "renewal_trigger"))


class GatewayPolicy(Base):
    __tablename__ = "gateway_policy"

    policy_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    allow_classical_fallback: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    allow_classical_only_meters: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    min_required_mode: Mapped[CryptoMode] = mapped_column(
        pg_enum(CryptoMode, "crypto_mode"), server_default=text("'classical'")
    )
    set_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))
    set_by: Mapped[str] = mapped_column(Text, server_default=text("'system'"))