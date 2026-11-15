"""The same labels as the Postgres enum types in backend/app/db/enums.py.

Keeping the strings identical means a reading or event can travel from the meter to
Supabase without anything in between translating it.
"""
from __future__ import annotations

from enum import Enum


class CryptoMode(str, Enum):
    classical = "classical"
    hybrid = "hybrid"
    pq_only = "pq_only"


class DeviceStatus(str, Enum):
    online = "online"
    migrating = "migrating"
    offline = "offline"


class FallbackType(str, Enum):
    automatic = "automatic"
    simulated = "simulated"
    deliberate_rollback = "deliberate_rollback"


class RenewalTrigger(str, Enum):
    scheduled = "scheduled"
    operator = "operator"


# The migration path: classical, then hybrid, then pure ML-KEM.
MODE_LADDER: tuple[CryptoMode, ...] = (CryptoMode.classical, CryptoMode.hybrid, CryptoMode.pq_only)


def mode_rank(mode: CryptoMode) -> int:
    """Position on the ladder. Higher means more post-quantum protection."""
    return MODE_LADDER.index(CryptoMode(mode))


def modes_up_to(mode: CryptoMode) -> list[str]:
    """Every mode a device offers when its target is `mode`, weakest first.

    The gateway's policy picks from this list, and the handshake signature covers it, so
    an attacker who edits the list is detected.
    """
    return [m.value for m in MODE_LADDER[: mode_rank(mode) + 1]]


def uses_kem(mode: CryptoMode) -> bool:
    return CryptoMode(mode) in (CryptoMode.hybrid, CryptoMode.pq_only)


def uses_x25519(mode: CryptoMode) -> bool:
    return CryptoMode(mode) in (CryptoMode.classical, CryptoMode.hybrid)
