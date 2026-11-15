"""The one-second batch the gateway sends to FastAPI.

The gateway groups every meter's readings for that second into one table, which is why
FastAPI can no longer tell which session a reading arrived on. That is the cost of the
termination model, and the reason the gateway signs itself toward FastAPI.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from pqc_common.models.records import (
    DeviceState,
    FallbackEventRecord,
    HandshakeEventRecord,
    KeyRenewalRecord,
    MigrationEventRecord,
    Reading,
    SessionRecord,
)
from pqc_common.timeutil import iso, now

BATCH_PROTOCOL_VERSION = 1


@dataclass
class Batch:
    gateway_id: str
    sent_at: datetime = field(default_factory=now)
    batch_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    sequence: int = 0
    readings: list[Reading] = field(default_factory=list)
    devices: list[DeviceState] = field(default_factory=list)
    sessions: list[SessionRecord] = field(default_factory=list)
    handshake_events: list[HandshakeEventRecord] = field(default_factory=list)
    migration_events: list[MigrationEventRecord] = field(default_factory=list)
    fallback_events: list[FallbackEventRecord] = field(default_factory=list)
    key_renewals: list[KeyRenewalRecord] = field(default_factory=list)
    gateway_buffer_held: int = 0
    rejected_readings: int = 0
    replayed: bool = False  # true when the batch waited in the gateway's buffer

    def is_empty(self) -> bool:
        return not (
            self.readings
            or self.sessions
            or self.handshake_events
            or self.migration_events
            or self.fallback_events
            or self.key_renewals
        )

    def to_dict(self) -> dict:
        return {
            "type": "batch",
            "protocol_version": BATCH_PROTOCOL_VERSION,
            "batch_id": self.batch_id,
            "sequence": self.sequence,
            "gateway_id": self.gateway_id,
            "sent_at": iso(self.sent_at),
            "replayed": self.replayed,
            "gateway_buffer_held": self.gateway_buffer_held,
            "rejected_readings": self.rejected_readings,
            "readings": [r.to_dict() for r in self.readings],
            "devices": [d.to_dict() for d in self.devices],
            "sessions": [s.to_dict() for s in self.sessions],
            "handshake_events": [e.to_dict() for e in self.handshake_events],
            "migration_events": [e.to_dict() for e in self.migration_events],
            "fallback_events": [e.to_dict() for e in self.fallback_events],
            "key_renewals": [k.to_dict() for k in self.key_renewals],
        }

    def summary(self) -> str:
        return (
            f"batch {self.sequence} readings={len(self.readings)} devices={len(self.devices)} "
            f"handshakes={len(self.handshake_events)} migrations={len(self.migration_events)} "
            f"fallbacks={len(self.fallback_events)} renewals={len(self.key_renewals)}"
            + (" (replayed)" if self.replayed else "")
        )
