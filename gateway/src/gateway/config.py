"""Gateway settings."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

GATEWAY_NAME = "GATEWAY"
CLOUD_NAME = "FASTAPI"


@dataclass
class GatewayConfig:
    # Meter side
    listen_host: str = "127.0.0.1"
    listen_port: int = 9443
    gateway_id: str = GATEWAY_NAME
    pki_root: Path = field(default_factory=lambda: Path("pki"))
    handshake_timeout: float = 10.0
    idle_timeout: float = 30.0  # no record for this long and the meter is marked offline

    # Cloud side
    cloud_url: str = "ws://127.0.0.1:8000/ws/gateway"
    cloud_name: str = CLOUD_NAME
    uplink_mode: str = "secure"  # secure: ML-KEM session inside the WebSocket. plain: JSON only
    uplink_target_mode: str = "pq_only"  # the gateway's own session runs at the top of the ladder
    batch_interval: float = 1.0
    uplink_buffer_batches: int = 900  # 15 minutes of batches, then drop the oldest
    reconnect_delay: float = 2.0
    uplink_renewal_seconds: float = 3600.0  # renew the cloud session's keys hourly. 0 turns it off
    reconnect_delay_max: float = 20.0

    # Validation
    value_min: float = 200.0
    value_max: float = 300.0
    max_clock_skew: float = 5.0  # seconds a reading may be ahead of the gateway
    max_reading_age: float = 3660.0  # one hour of buffer plus a minute of slack
    dedupe_window: int = 7200  # timestamps remembered per meter
