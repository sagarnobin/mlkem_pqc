from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import GatewayPolicy


async def get_current_policy(session: AsyncSession) -> GatewayPolicy | None:
    """The policy is one row. If extra rows ever exist, the newest one wins."""
    result = await session.execute(select(GatewayPolicy).order_by(GatewayPolicy.set_at.desc()).limit(1))
    return result.scalars().first()