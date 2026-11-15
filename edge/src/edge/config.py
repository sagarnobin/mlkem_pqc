"""Edge settings. The defaults are the spec's defaults."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

GATEWAY_NAME = "GATEWAY"
DEFAULT_PKI_ROOT = Path("pki")


@dataclass
class EdgeConfig:
    gateway_host: str = "127.0.0.1"
    gateway_port: int = 9443
    fleet_size: int = 15
    device_prefix: str = "METER-"
    firmware_version: str = "1.4.2"
    gateway_name: str = GATEWAY_NAME
    pki_root: Path = field(default_factory=lambda: DEFAULT_PKI_ROOT)

    reading_interval: float = 1.0  # one reading per meter per second
    value_min: float = 200.0  # watts
    value_max: float = 300.0

    buffer_capacity: int = 3600  # one hour of readings, then drop the oldest
    catchup_per_second: int = 120  # buffered readings sent per second after a reconnect

    renewal_seconds: float = 3600.0  # a fresh key exchange every hour
    heartbeat_seconds: float = 5.0  # keeps the link alive while a meter is stopped
    handshake_timeout: float = 10.0
    reconnect_delay: float = 2.0
    reconnect_delay_max: float = 20.0

    seed: int | None = None  # fixes the random readings, for reproducible demos

    def device_ids(self) -> list[str]:
        return [f"{self.device_prefix}{i:03d}" for i in range(1, self.fleet_size + 1)]

    def display_name(self, index: int) -> str | None:
        """A to O on the dashboard. A display name only: the meter keeps its ID for life."""
        return chr(ord("A") + index) if index < 26 else None
