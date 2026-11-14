from datetime import datetime

from pydantic import BaseModel, ConfigDict


class ReadingOut(BaseModel):
    """One reading of one meter at one second."""

    model_config = ConfigDict(from_attributes=True)

    sensor_id: str
    timestamp: datetime
    value: float  # watts
    delayed: bool


class ReadingsPage(BaseModel):
    """One page of readings, newest first."""

    items: list[ReadingOut]
    count: int  # number of items in this page
    limit: int
    offset: int
    has_more: bool  # true when another page exists after this one