"""Every control the spec lists, in one place.

A control reaches a meter two ways and behaves identically either way: typed at the edge
terminal, or sent down from the dashboard through FastAPI and the gateway. The two groups
are kept apart on purpose: protocol commands would exist in a real system, simulator
controls are demo only.
"""
from __future__ import annotations

from pqc_common.models import CryptoMode, mode_rank
from pqc_common.protocol.messages import PROTOCOL_COMMANDS, SIMULATOR_COMMANDS

from edge.meter import Meter


def _ok(detail: str) -> dict:
    return {"ok": True, "detail": detail}


def _fail(detail: str) -> dict:
    return {"ok": False, "detail": detail}


def apply_control(meter: Meter, command: str, params: dict) -> dict:
    """Run one control against one meter. Returns the acknowledgement sent back up."""
    command = command.strip().lower()

    if command == "start":
        if meter.running:
            return _ok(f"{meter.device_id} was already running")
        meter.start()
        return _ok(f"{meter.device_id} started")

    if command == "stop":
        if not meter.running:
            return _ok(f"{meter.device_id} was already stopped")
        meter.stop()
        return _ok(f"{meter.device_id} stopped")

    if command == "force_legacy":
        on = bool(params.get("enabled", True))
        meter.forced_legacy = on
        if on:
            meter.target_mode = CryptoMode.classical
        return _ok(f"{meter.device_id} forced legacy {'on' if on else 'off'}")

    if command == "simulate_outage":
        on = bool(params.get("enabled", True))
        meter.outage = on
        return _ok(f"{meter.device_id} link {'cut' if on else 'restored'}")

    if command == "request_migration":
        label = str(params.get("to_mode") or params.get("mode") or CryptoMode.pq_only.value)
        try:
            target = CryptoMode(label)
        except ValueError:
            return _fail(f"{label!r} is not a mode: use classical, hybrid or pq_only")
        if meter.forced_legacy and target != CryptoMode.classical:
            return _fail(f"{meter.device_id} is forced legacy: clear that first")
        if not meter.ml_kem_capable and mode_rank(target) > 0:
            return _fail(f"{meter.device_id} cannot do ML-KEM")
        if target == meter.current_mode:
            return _ok(f"{meter.device_id} is already in {target.value}")
        meter.target_mode = target
        return _ok(f"{meter.device_id} asked to move to {target.value}")

    if command == "simulate_mlkem_failure":
        reason = str(params.get("reason") or "simulated_mlkem_failure")
        meter.fail_next_kem = reason
        return _ok(f"{meter.device_id} will fail its next ML-KEM handshake with {reason}")

    if command == "renew_keys":
        # Bring the next scheduled renewal forward to now; the link picks it up on its next pass.
        from pqc_common.timeutil import now

        if not meter.link_up:
            return _fail(f"{meter.device_id} has no session to renew")
        meter.next_renewal_at = now()
        meter.renewal_trigger = "operator"
        return _ok(f"{meter.device_id} will renew its keys now")

    known = ", ".join(sorted(PROTOCOL_COMMANDS | SIMULATOR_COMMANDS))
    return _fail(f"{command!r} is not a control. Known: {known}")


HELP = """
Controls (target is a meter ID, a number, or all)

  list                         one line per meter
  start <target>               begin readings
  stop <target>                end readings
  legacy <target> [on|off]     behave as classical only
  outage <target> [on|off]     cut the link, so readings buffer
  migrate <target> [mode]      ask to move to hybrid or pq_only (default pq_only)
  rollback <target>            back to classical, logged as a deliberate rollback
  failkem <target> [reason]    next ML-KEM handshake fails, then falls back
  renew <target>               renew session keys now
  help                         this text
  quit                         stop the fleet and exit
""".strip()


def parse_cli(line: str, device_ids: list[str]) -> tuple[list[str], str, dict] | None:
    """Turn one typed line into (targets, command, params). None means the line said nothing."""
    parts = line.strip().split()
    if not parts:
        return None
    verb, args = parts[0].lower(), parts[1:]

    if verb in ("list", "status", "help", "quit", "exit"):
        return [], verb, {}

    if not args:
        raise ValueError(f"{verb} needs a target, for example '{verb} 3' or '{verb} all'")
    targets = _resolve_targets(args[0], device_ids)
    rest = args[1:]

    if verb == "start":
        return targets, "start", {}
    if verb == "stop":
        return targets, "stop", {}
    if verb == "legacy":
        return targets, "force_legacy", {"enabled": _switch(rest)}
    if verb == "outage":
        return targets, "simulate_outage", {"enabled": _switch(rest)}
    if verb == "migrate":
        return targets, "request_migration", {"to_mode": rest[0] if rest else CryptoMode.pq_only.value}
    if verb == "rollback":
        return targets, "request_migration", {"to_mode": CryptoMode.classical.value}
    if verb == "failkem":
        return targets, "simulate_mlkem_failure", {"reason": rest[0] if rest else "simulated_mlkem_failure"}
    if verb == "renew":
        return targets, "renew_keys", {}
    raise ValueError(f"{verb!r} is not a command. Type help.")


def _switch(rest: list[str]) -> bool:
    if not rest:
        return True
    return rest[0].lower() not in ("off", "false", "0", "no")


def _resolve_targets(token: str, device_ids: list[str]) -> list[str]:
    if token.lower() == "all":
        return list(device_ids)
    return [resolve_device_id(token, device_ids)]


def resolve_device_id(token: str, device_ids: list[str]) -> str:
    """Accept METER-003, meter-3, or plain 3."""
    token = token.strip()
    if token in device_ids:
        return token
    upper = token.upper()
    if upper in device_ids:
        return upper
    digits = upper.replace("METER-", "")
    if digits.isdigit():
        candidate = f"METER-{int(digits):03d}"
        if candidate in device_ids:
            return candidate
    raise ValueError(f"no meter matches {token!r}")
