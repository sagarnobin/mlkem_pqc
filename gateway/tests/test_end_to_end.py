"""The real thing: the edge process and the gateway talking over a socket.

These tests start a gateway listener and a small fleet, then watch the batches the gateway
would send to FastAPI. Everything here is a real ML-KEM handshake over real TCP.
"""
from __future__ import annotations

import asyncio
import contextlib
import socket
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from pqc_common.crypto import ensure_pki, load_identity
from pqc_common.models import Batch, CryptoMode, DeviceStatus, FallbackType
from pqc_common.protocol import Reason

from edge.config import EdgeConfig
from edge.fleet import Fleet
from gateway.config import GatewayConfig
from gateway.meter_server import MeterServer
from gateway.state import GatewayState

MODE = CryptoMode


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@dataclass
class Collected:
    """What a FastAPI endpoint would have received, accumulated over the test."""

    batches: list[Batch] = field(default_factory=list)
    readings: list = field(default_factory=list)
    sessions: list = field(default_factory=list)
    handshakes: list = field(default_factory=list)
    migrations: list = field(default_factory=list)
    fallbacks: list = field(default_factory=list)
    renewals: list = field(default_factory=list)

    def absorb(self, batch: Batch) -> None:
        self.batches.append(batch)
        self.readings.extend(batch.readings)
        self.sessions.extend(batch.sessions)
        self.handshakes.extend(batch.handshake_events)
        self.migrations.extend(batch.migration_events)
        self.fallbacks.extend(batch.fallback_events)
        self.renewals.extend(batch.key_renewals)


async def until(predicate, timeout: float = 20.0) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.1)
    return predicate()


@contextlib.asynccontextmanager
async def harness(pki: Path, *, meters: int = 2, renewal_seconds: float = 3600.0, **policy):
    port = free_port()
    device_ids = [f"METER-{i:03d}" for i in range(1, meters + 1)]
    ensure_pki(pki, device_ids + ["GATEWAY", "FASTAPI"])

    gateway_config = GatewayConfig(listen_port=port, pki_root=pki, idle_timeout=10.0)
    state = GatewayState(gateway_config)
    for key, value in policy.items():
        setattr(state.policy, key, value)
    server = MeterServer(gateway_config, state, load_identity(pki, "GATEWAY"))

    edge_config = EdgeConfig(
        gateway_port=port, fleet_size=meters, pki_root=pki, seed=11, renewal_seconds=renewal_seconds,
        reconnect_delay=0.5, reconnect_delay_max=1.0,
    )
    fleet = Fleet(edge_config)
    collected = Collected()

    async def collect() -> None:
        sequence = 0
        while True:
            await asyncio.sleep(0.5)
            sequence += 1
            collected.absorb(state.build_batch(sequence))

    tasks = [
        asyncio.create_task(server.run(), name="server"),
        asyncio.create_task(fleet.run(), name="fleet"),
        asyncio.create_task(collect(), name="collect"),
    ]
    try:
        yield fleet, state, collected
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await fleet.shutdown()


def test_the_fleet_connects_and_its_readings_reach_the_batch(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with harness(tmp_path) as (fleet, state, collected):
            assert await until(lambda: len(state.connected) == 2), "both meters should connect"
            assert await until(lambda: len(collected.readings) >= 4)

            # Every meter started classical, as the spec says.
            assert all(d.current_mode == MODE.classical for d in state.devices.values())
            assert all(d.status == DeviceStatus.online for d in state.devices.values())

            # One handshake each, successful, offering only classical.
            successes = [h for h in collected.handshakes if h.success]
            assert {h.device_id for h in successes} == {"METER-001", "METER-002"}
            assert successes[0].modes_offered == ["classical"]

            # A session row per meter, still open.
            assert {s.participant_a for s in collected.sessions} == {"METER-001", "METER-002"}
            assert all(s.participant_b == "GATEWAY" for s in collected.sessions)

            # The two meters produce the same second, which is why the key needs both columns.
            by_second: dict = {}
            for reading in collected.readings:
                by_second.setdefault(reading.timestamp, set()).add(reading.sensor_id)
            assert any(len(ids) == 2 for ids in by_second.values())
            assert all(200.0 <= r.value <= 300.0 for r in collected.readings)

            # In steady state nothing is delayed. A cold start can mark its first readings
            # delayed, because the first tick can land before the handshake finishes, so
            # measure from here rather than from the beginning.
            collected.readings.clear()
            assert await until(lambda: len(collected.readings) >= 4)
            assert not any(r.delayed for r in collected.readings)

    asyncio.run(scenario())


def test_migration_opens_a_new_session_before_closing_the_old_one(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with harness(tmp_path) as (fleet, state, collected):
            assert await until(lambda: len(state.connected) == 2)
            first_session = state.devices["METER-001"].session_id

            result = await fleet.apply_command("METER-001", "request_migration", {"to_mode": "pq_only"})
            assert result["ok"]

            assert await until(lambda: state.devices["METER-001"].current_mode == MODE.pq_only)
            assert await until(lambda: any(m.success for m in collected.migrations))

            migration = next(m for m in collected.migrations if m.success)
            assert (migration.from_mode, migration.to_mode) == (MODE.classical, MODE.pq_only)
            assert state.devices["METER-001"].session_id != first_session

            # The old session closed with 'migration', and the new one is a pure ML-KEM session.
            closed = [s for s in collected.sessions if s.session_id == first_session and s.ended_at]
            assert closed and closed[-1].end_reason == Reason.MIGRATION
            # The closing row keeps the time the session really started, so an upsert on
            # session_id does not lose it.
            opened = next(s for s in collected.sessions if s.session_id == first_session and not s.ended_at)
            assert closed[-1].started_at == opened.started_at
            assert closed[-1].ended_at > closed[-1].started_at
            pq_handshake = [h for h in collected.handshakes if h.mode_agreed == MODE.pq_only and h.success]
            assert pq_handshake and pq_handshake[-1].modes_offered == ["classical", "hybrid", "pq_only"]

            # The other meter was not touched.
            assert state.devices["METER-002"].current_mode == MODE.classical

            # Readings keep flowing on the new session.
            before = len(collected.readings)
            assert await until(lambda: len(collected.readings) > before + 1)

    asyncio.run(scenario())


def test_an_outage_buffers_readings_and_the_catch_up_is_marked_delayed(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with harness(tmp_path, meters=1) as (fleet, state, collected):
            assert await until(lambda: len(state.connected) == 1)
            meter = fleet.meters["METER-001"]

            await fleet.apply_command("METER-001", "simulate_outage", {"enabled": True})
            assert await until(lambda: state.devices["METER-001"].status == DeviceStatus.offline)
            assert await until(lambda: len(meter.buffer) >= 2), "readings should pile up locally"
            held = len(meter.buffer)

            await fleet.apply_command("METER-001", "simulate_outage", {"enabled": False})
            assert await until(lambda: len(state.connected) == 1)
            assert await until(lambda: len(meter.buffer) == 0), "the buffer should drain after reconnect"

            # The buffer empties when the meter sends, which is a moment before the gateway
            # has batched the readings, so wait for the count rather than reading it now.
            def delayed_readings() -> list:
                return [r for r in collected.readings if r.delayed]

            assert await until(lambda: len(delayed_readings()) >= held)
            delayed = delayed_readings()
            # Oldest first, and the catch-up readings are older than the live ones around them.
            assert delayed == sorted(delayed, key=lambda r: r.timestamp)
            assert len({r.timestamp for r in collected.readings}) == len(collected.readings)

            # The link coming back is a full new handshake, so there are two successful ones.
            assert len([h for h in collected.handshakes if h.success]) >= 2

    asyncio.run(scenario())


def test_a_simulated_mlkem_failure_falls_back_to_classical(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with harness(tmp_path, meters=1) as (fleet, state, collected):
            assert await until(lambda: len(state.connected) == 1)

            # Arm the failure, then ask the meter to move up. The ML-KEM handshake must fail
            # and the meter must come back on classical rather than go dark.
            await fleet.apply_command("METER-001", "simulate_mlkem_failure", {"reason": "simulated_mlkem_failure"})
            await fleet.apply_command("METER-001", "request_migration", {"to_mode": "pq_only"})

            assert await until(lambda: any(not m.success for m in collected.migrations))
            failed = next(m for m in collected.migrations if not m.success)
            assert failed.to_mode == MODE.pq_only
            assert failed.failure_reason == "simulated_mlkem_failure"

            # Staying classical because ML-KEM would not start is a fallback, and it is
            # logged as a simulated one because an operator armed it.
            assert await until(lambda: bool(collected.fallbacks))
            fallback = collected.fallbacks[-1]
            assert fallback.fallback_type == FallbackType.simulated
            assert fallback.reason == "simulated_mlkem_failure"

            # It is still online, still classical, still sending.
            assert state.devices["METER-001"].current_mode == MODE.classical
            assert await until(lambda: state.devices["METER-001"].status == DeviceStatus.online)
            failures = [h for h in collected.handshakes if not h.success]
            assert failures and failures[-1].failure_reason == "simulated_mlkem_failure"

    asyncio.run(scenario())


def test_a_failure_between_hybrid_and_pure_mlkem_is_not_a_fallback(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with harness(tmp_path, meters=1) as (fleet, state, collected):
            assert await until(lambda: len(state.connected) == 1)
            await fleet.apply_command("METER-001", "request_migration", {"to_mode": "hybrid"})
            assert await until(lambda: state.devices["METER-001"].current_mode == MODE.hybrid)
            session_id = state.devices["METER-001"].session_id

            await fleet.apply_command("METER-001", "simulate_mlkem_failure", {"reason": "simulated_mlkem_failure"})
            await fleet.apply_command("METER-001", "request_migration", {"to_mode": "pq_only"})

            assert await until(lambda: any(not m.success for m in collected.migrations))
            failed = next(m for m in collected.migrations if not m.success)
            assert (failed.from_mode, failed.to_mode, failed.resulting_mode) == (MODE.hybrid, MODE.pq_only, MODE.hybrid)
            assert failed.failure_reason == "simulated_mlkem_failure"

            # Still hybrid on the session it had, so nothing fell back and nothing says it did.
            assert await until(lambda: state.devices["METER-001"].status == DeviceStatus.online)
            assert state.devices["METER-001"].current_mode == MODE.hybrid
            assert state.devices["METER-001"].session_id == session_id
            before = len(collected.readings)
            assert await until(lambda: len(collected.readings) > before)
            assert collected.fallbacks == []

    asyncio.run(scenario())


async def reconnect_a_hybrid_meter_with_mlkem_failing(fleet, state, collected) -> None:
    """Move the meter to hybrid, cut its link, and restore it with ML-KEM armed to fail once."""
    assert await until(lambda: len(state.connected) == 1)
    await fleet.apply_command("METER-001", "request_migration", {"to_mode": "hybrid"})
    assert await until(lambda: state.devices["METER-001"].current_mode == MODE.hybrid)

    await fleet.apply_command("METER-001", "simulate_outage", {"enabled": True})
    assert await until(lambda: state.devices["METER-001"].status == DeviceStatus.offline)
    await fleet.apply_command("METER-001", "simulate_mlkem_failure", {"reason": "simulated_mlkem_failure"})
    await fleet.apply_command("METER-001", "simulate_outage", {"enabled": False})

    assert await until(lambda: any(not h.success for h in collected.handshakes))
    assert await until(lambda: len(state.connected) == 1
                       and state.devices["METER-001"].status == DeviceStatus.online)


def test_a_meter_coming_back_falls_back_to_classical_when_mlkem_will_not_start(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with harness(tmp_path, meters=1) as (fleet, state, collected):
            await reconnect_a_hybrid_meter_with_mlkem_failing(fleet, state, collected)

            # No session to keep this time, so the meter opens a classical one and says so.
            assert state.devices["METER-001"].current_mode == MODE.classical
            assert await until(lambda: bool(collected.fallbacks))
            fallback = collected.fallbacks[-1]
            assert (fallback.fallback_type, fallback.reason) == (FallbackType.simulated, "simulated_mlkem_failure")
            failure = next(h for h in collected.handshakes if not h.success)
            assert (failure.mode_agreed, failure.failure_reason) == (MODE.hybrid, "simulated_mlkem_failure")

            before = len(collected.readings)
            assert await until(lambda: len(collected.readings) > before)

    asyncio.run(scenario())


def test_with_classical_fallback_forbidden_a_meter_coming_back_retries_its_own_mode(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with harness(tmp_path, meters=1, allow_classical_fallback=False) as (fleet, state, collected):
            await reconnect_a_hybrid_meter_with_mlkem_failing(fleet, state, collected)

            # The policy shuts the classical door, so the meter waits and tries hybrid again.
            assert state.devices["METER-001"].current_mode == MODE.hybrid
            assert collected.fallbacks == []
            # The only classical session is the one it started in, before it was protected.
            assert len({s.session_id for s in collected.sessions if s.mode == MODE.classical}) == 1

            before = len(collected.readings)
            assert await until(lambda: len(collected.readings) > before)

    asyncio.run(scenario())


def test_a_rollback_is_logged_as_a_deliberate_fallback(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with harness(tmp_path, meters=1) as (fleet, state, collected):
            assert await until(lambda: len(state.connected) == 1)
            await fleet.apply_command("METER-001", "request_migration", {"to_mode": "hybrid"})
            assert await until(lambda: state.devices["METER-001"].current_mode == MODE.hybrid)

            await fleet.apply_command("METER-001", "force_legacy", {"enabled": True})
            assert await until(lambda: state.devices["METER-001"].current_mode == MODE.classical)
            assert await until(lambda: bool(collected.fallbacks))

            fallback = collected.fallbacks[-1]
            assert fallback.fallback_type == FallbackType.deliberate_rollback
            assert fallback.reason == Reason.OPERATOR_ROLLBACK
            assert fallback.device_id == "METER-001"

    asyncio.run(scenario())


def test_key_renewal_happens_on_the_same_session(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with harness(tmp_path, meters=1, renewal_seconds=2.0) as (fleet, state, collected):
            assert await until(lambda: len(state.connected) == 1)
            session_id = state.devices["METER-001"].session_id

            assert await until(lambda: bool(collected.renewals), timeout=15)
            assert collected.renewals[0].session_id == session_id
            # Renewal does not open a new session, and readings carry on.
            assert state.devices["METER-001"].session_id == session_id
            before = len(collected.readings)
            assert await until(lambda: len(collected.readings) > before)

    asyncio.run(scenario())


def test_an_operator_renewal_is_recorded_as_one_and_resets_the_timer(tmp_path: Path) -> None:
    async def scenario() -> None:
        from pqc_common.models import RenewalTrigger

        async with harness(tmp_path, meters=1) as (fleet, state, collected):
            assert await until(lambda: state.devices.get("METER-001") is not None
                               and state.devices["METER-001"].next_renewal_at is not None)
            due_before = state.devices["METER-001"].next_renewal_at

            await asyncio.sleep(1.1)  # so the new due time is visibly later
            assert state.queue_command("METER-001", "renew_keys", {})["ok"]
            assert await until(lambda: bool(collected.renewals), timeout=15)
            assert [r.triggered_by for r in collected.renewals] == [RenewalTrigger.operator]
            # The meter reported its next renewal straight after, an hour from now again.
            assert await until(lambda: state.devices["METER-001"].next_renewal_at > due_before)

    asyncio.run(scenario())


def test_a_policy_floor_refuses_a_classical_meter(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with harness(tmp_path, meters=1, min_required_mode=MODE.hybrid) as (fleet, state, collected):
            # The meter starts classical, which this policy will not admit.
            assert await until(lambda: any(not h.success for h in collected.handshakes))
            failure = next(h for h in collected.handshakes if not h.success)
            assert failure.failure_reason == Reason.POLICY_REQUIRES_PQ
            assert state.devices["METER-001"].status == DeviceStatus.offline

            # Asking it to move up gets it admitted.
            await fleet.apply_command("METER-001", "request_migration", {"to_mode": "hybrid"})
            assert await until(lambda: len(state.connected) == 1, timeout=25)
            assert state.devices["METER-001"].current_mode == MODE.hybrid

    asyncio.run(scenario())


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
