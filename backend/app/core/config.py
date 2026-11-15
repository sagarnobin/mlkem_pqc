from functools import lru_cache
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "development"
    host: str = "127.0.0.1"
    port: int = 8000
    cors_origins: str = "http://localhost:5173"
    database_url: str
    pki_root: Path = Path(__file__).resolve().parents[3] / "pki"
    gateway_id: str = "GATEWAY"
    gateway_min_mode: str = "pq_only"
    gateway_handshake_timeout: float = 10.0
    allow_plain_gateway_uplink: bool = False

    @field_validator("database_url")
    @classmethod
    def use_asyncpg_driver(cls, v: str) -> str:
        """Accept the plain Supabase URI and switch it to the asyncpg driver."""
        v = v.strip()
        if v.startswith("postgres://"):
            v = "postgresql://" + v[len("postgres://"):]
        if v.startswith("postgresql://"):
            v = "postgresql+asyncpg://" + v[len("postgresql://"):]
        return v

    @field_validator("gateway_min_mode")
    @classmethod
    def validate_gateway_min_mode(cls, value: str) -> str:
        if value not in {"classical", "hybrid", "pq_only"}:
            raise ValueError("GATEWAY_MIN_MODE must be classical, hybrid or pq_only")
        return value

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
