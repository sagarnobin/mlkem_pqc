"""The security policy the gateway enforces at handshake time.

The three fields are the ones the gateway_policy table already has. The dashboard can
change them through FastAPI; the gateway keeps the last policy it was told, including
while the cloud link is down, so meters keep being admitted on known rules.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from pqc_common.models import CryptoMode, mode_rank
from pqc_common.protocol import Reason
from pqc_common.timeutil import iso, now


@dataclass
class Policy:
    allow_classical_fallback: bool = True
    allow_classical_only_meters: bool = True
    min_required_mode: CryptoMode = CryptoMode.classical
    set_by: str = "system"
    set_at: datetime = field(default_factory=now)

    def snapshot(self) -> dict:
        return {
            "allow_classical_fallback": self.allow_classical_fallback,
            "allow_classical_only_meters": self.allow_classical_only_meters,
            "min_required_mode": CryptoMode(self.min_required_mode).value,
            "set_by": self.set_by,
            "set_at": iso(self.set_at),
        }

    def update(self, values: dict, set_by: str = "dashboard") -> dict:
        """Apply a policy change from the cloud. Unknown keys are ignored on purpose."""
        changed = {}
        if "allow_classical_fallback" in values:
            self.allow_classical_fallback = bool(values["allow_classical_fallback"])
            changed["allow_classical_fallback"] = self.allow_classical_fallback
        if "allow_classical_only_meters" in values:
            self.allow_classical_only_meters = bool(values["allow_classical_only_meters"])
            changed["allow_classical_only_meters"] = self.allow_classical_only_meters
        if "min_required_mode" in values:
            self.min_required_mode = CryptoMode(str(values["min_required_mode"]))
            changed["min_required_mode"] = self.min_required_mode.value
        if changed:
            self.set_by = set_by
            self.set_at = now()
        return changed

    def choose(
        self,
        modes_offered: list[str],
        preferred: str,
        client_id: str,
        last_mode: CryptoMode | None = None,
    ) -> tuple[CryptoMode | None, str | None]:
        """Pick the mode for a handshake, or refuse with a reason code."""
        try:
            offered = [CryptoMode(m) for m in modes_offered]
        except ValueError:
            return None, Reason.PROTOCOL_ERROR
        if not offered:
            return None, Reason.NO_SHARED_MODE

        if offered == [CryptoMode.classical] and not self.allow_classical_only_meters:
            return None, Reason.CLASSICAL_NOT_ALLOWED

        floor = mode_rank(self.min_required_mode)
        allowed = [m for m in offered if mode_rank(m) >= floor]
        if not allowed:
            return None, Reason.POLICY_REQUIRES_PQ

        try:
            wanted = CryptoMode(preferred)
        except ValueError:
            wanted = max(allowed, key=mode_rank)
        chosen = wanted if wanted in allowed else max(allowed, key=mode_rank)

        # Refusing fallback means refusing to let a meter that was protected come back weaker.
        if (
            not self.allow_classical_fallback
            and chosen == CryptoMode.classical
            and last_mode is not None
            and mode_rank(last_mode) > 0
        ):
            return None, Reason.CLASSICAL_NOT_ALLOWED

        return chosen, None
