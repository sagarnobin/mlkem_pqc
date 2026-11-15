import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class CommandAccepted(BaseModel):
    """Answer to a control request. 'sent' means the gateway got the command, not that it has finished."""

    command_id: uuid.UUID
    device_id: str | None
    command: str
    status: Literal["sent"] = "sent"


class SimulateFailureBody(BaseModel):
    """Optional body for simulate-mlkem-failure."""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(default="mlkem_handshake_failed", min_length=1, max_length=100)