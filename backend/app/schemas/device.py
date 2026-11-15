import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.db.enums import CryptoMode, DeviceStatus


class DeviceOut(BaseModel):
    """What the API returns for one meter."""

    model_config = ConfigDict(from_attributes=True)  # lets Pydantic read a database row directly

    device_id: str
    display_name: str | None
    firmware_version: str
    status: DeviceStatus
    current_mode: CryptoMode
    target_mode: CryptoMode
    ml_kem_capable: bool
    buffer_held: int
    next_renewal_at: datetime | None
    session_id: uuid.UUID | None
    last_reading_at: datetime | None
    created_at: datetime
    updated_at: datetime