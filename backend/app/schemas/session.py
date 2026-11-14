import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, computed_field

from app.db.enums import CryptoMode
from app.schemas.event import HandshakeEventOut


class SessionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    session_id: uuid.UUID
    participant_a: str  # meter ID or 'GATEWAY'
    participant_b: str  # 'GATEWAY' or 'FASTAPI'
    mode: CryptoMode
    started_at: datetime
    ended_at: datetime | None
    end_reason: str | None

    @computed_field  # not stored in the database: worked out from ended_at
    @property
    def active(self) -> bool:
        return self.ended_at is None


class SessionDetail(SessionOut):
    """A session together with the handshake attempts that belong to it."""

    handshakes: list[HandshakeEventOut]