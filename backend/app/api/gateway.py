from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException

from app.api.deps import SessionDep
from app.db.models import GatewayPolicy
from app.schemas.policy import PolicyOut, PolicyUpdate
from app.services.policy import get_current_policy

router = APIRouter(prefix="/gateway", tags=["gateway"])


@router.get("/policy", response_model=PolicyOut)
async def get_policy(session: SessionDep):
    """The active security policy enforced by the gateway."""
    policy = await get_current_policy(session)
    if policy is None:
        raise HTTPException(status_code=404, detail="no gateway policy is configured")
    return policy


@router.put("/policy", response_model=PolicyOut)
async def update_policy(body: PolicyUpdate, session: SessionDep):
    """Replace the policy. Contradictory combinations are rejected with 422 and the policy stays as it was."""
    policy = await get_current_policy(session)
    if policy is None:  # e.g. after a reset: create the single row
        policy = GatewayPolicy()
        session.add(policy)
    policy.allow_classical_fallback = body.allow_classical_fallback
    policy.allow_classical_only_meters = body.allow_classical_only_meters
    policy.min_required_mode = body.min_required_mode
    policy.set_at = datetime.now(timezone.utc)
    policy.set_by = body.set_by
    await session.commit()
    await session.refresh(policy)
    return policy