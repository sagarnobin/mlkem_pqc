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
    created_at: datetime
    updated_at: datetime