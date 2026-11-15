import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.db.enums import CryptoMode, FallbackType


class HandshakeEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    event_id: uuid.UUID
    session_id: uuid.UUID
    device_id: str | None  # empty for the gateway-to-FastAPI session
    modes_offered: list[str]
    mode_agreed: CryptoMode
    success: bool
    failure_reason: str | None
    occurred_at: datetime


class MigrationEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    event_id: uuid.UUID
    device_id: str
    from_mode: CryptoMode
    to_mode: CryptoMode
    success: bool
    failure_reason: str | None
    occurred_at: datetime


class FallbackEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    event_id: uuid.UUID
    device_id: str | None
    session_id: uuid.UUID
    fallback_type: FallbackType
    reason: str | None
    occurred_at: datetime
    alert_acknowledged: bool