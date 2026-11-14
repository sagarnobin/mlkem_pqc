"""Shared FastAPI dependencies and query parameter types."""
from typing import Annotated

from fastapi import Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session

# Use as a route parameter:  async def my_route(session: SessionDep): ...
SessionDep = Annotated[AsyncSession, Depends(get_session)]

# Paging for list endpoints:  limit: LimitParam = 50, offset: OffsetParam = 0
LimitParam = Annotated[int, Query(ge=1, le=500)]
OffsetParam = Annotated[int, Query(ge=0)]