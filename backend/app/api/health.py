from fastapi import APIRouter, HTTPException
from sqlalchemy import text

from app.core.config import get_settings
from app.db.session import db_configured, get_engine

router = APIRouter(tags=["health"])


@router.get("/health")
async def health() -> dict:
    """Server is up. Does not touch the database."""
    return {"status": "ok", "env": get_settings().app_env}


@router.get("/health/db")
async def health_db() -> dict:
    """Server can reach the database."""
    if not db_configured():
        raise HTTPException(status_code=503, detail="DATABASE_URL is not set")
    try:
        async with get_engine().connect() as conn:
            await conn.execute(text("select 1"))
    except Exception as exc:  # report the cause, never the connection string
        raise HTTPException(status_code=503, detail=f"database unreachable: {type(exc).__name__}") from exc
    return {"status": "ok", "database": "reachable"}
