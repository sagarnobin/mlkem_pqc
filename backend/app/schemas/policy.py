import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.db.enums import CryptoMode


class PolicyOut(BaseModel):
    """The active gateway policy."""

    model_config = ConfigDict(from_attributes=True)

    policy_id: uuid.UUID
    allow_classical_fallback: bool
    allow_classical_only_meters: bool
    min_required_mode: CryptoMode
    set_at: datetime
    set_by: str


class PolicyUpdate(BaseModel):
    """Body of PUT /gateway/policy. All three settings are required: a PUT replaces the whole policy."""

    model_config = ConfigDict(extra="forbid")  # a misspelled field name is an error, not silently ignored

    allow_classical_fallback: bool
    allow_classical_only_meters: bool
    min_required_mode: CryptoMode
    set_by: str = Field(default="operator", min_length=1, max_length=50)

    @model_validator(mode="after")
    def reject_contradictory_combination(self):
        # A minimum above 'classical' already forbids classical sessions, so allowing them contradicts it.
        if self.min_required_mode != CryptoMode.classical and (
            self.allow_classical_fallback or self.allow_classical_only_meters
        ):
            raise ValueError(
                "min_required_mode above 'classical' forbids classical sessions, so "
                "allow_classical_fallback and allow_classical_only_meters must both be false"
            )
        return self