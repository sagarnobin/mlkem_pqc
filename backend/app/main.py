from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import controls, devices, events, gateway, health, readings, sessions
from app.core.config import get_settings
from app.db.session import dispose_engine
from app.ws.dashboard import DashboardHub, router as dashboard_ws_router
from app.ws.gateway import GatewayConnections, router as gateway_ws_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    from pqc_common.crypto import ensure_pki, load_identity

    settings = get_settings()
    ensure_pki(settings.pki_root, ["FASTAPI", settings.gateway_id])
    app.state.gateway_identity = load_identity(settings.pki_root, "FASTAPI")
    try:
        yield
    finally:
        await dispose_engine()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="PQC Security Monitor API", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.gateway_connections = GatewayConnections()
    app.state.dashboard_hub = DashboardHub()
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/")
    async def welcome() -> dict[str, str]:
        return {
            "message": "Welcome to the PQC Security Monitor API",
            "docs": "/docs",
            "health": "/health",
        }

    app.include_router(health.router)
    app.include_router(devices.router)
    app.include_router(readings.router)
    app.include_router(sessions.router)
    app.include_router(events.router)
    app.include_router(gateway.router)
    app.include_router(controls.protocol)
    app.include_router(controls.simulator)
    app.include_router(gateway_ws_router)
    app.include_router(dashboard_ws_router)
    return app


app = create_app()