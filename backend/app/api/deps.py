"""Shared FastAPI dependencies."""
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session

# Use as a route parameter:  async def my_route(session: SessionDep): ...
SessionDep = Annotated[AsyncSession, Depends(get_session)]