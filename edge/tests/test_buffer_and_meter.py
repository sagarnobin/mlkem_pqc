"""The device object and its buffer: the rules the spec sets out for both."""
from __future__ import annotations

import asyncio
from datetime import timedelta

from pqc_common.models import CryptoMode, Reading
from pqc_common.timeutil import now_second

from edge.buffer import ReadingBuffer
from edge.config import EdgeConfig
from edge.controls import apply_control, parse_cli, resolve_device_id
from edge.meter import Meter


def reading(second: int) -> Reading:
    return Reading(sensor_id="METER-001", timestamp=now_second() + timedelta(seconds=second), value=250.0)


def test_buffer_holds_an_hour_then_drops_the_oldest() -> None:
    buffer = ReadingBuffer(capacity=3600)
    for i in range(3600):
        buffer.add(reading(i))
    assert len(buffer) == 3600 and buffer.is_full and buffer.dropped == 0

    buffer.add(reading(3600))
    assert len(buffer) == 3600
    assert buffer.dropped == 1
    assert buffer.peek_oldest().timestamp == reading(1).timestamp  # the first one fell out


def test_buffer_marks_everything_delayed_and_drains_oldest_first() -> None:
    buffer = ReadingBuffer(capacity=10)
    for i in range(5):
        buffer.add(reading(i))
    taken = buffer.take(3)
    assert [r.timestamp for r in taken] == [reading(i).timestamp for i in range(3)]
    assert all(r.delayed for r in taken)
    assert len(buffer) == 2


def test_readings_are_in_range_with_one_decimal() -> None:
    meter = Meter("METER-001", "A", EdgeConfig(seed=1))
    values = [meter.generate(now_second()).value for _ in range(500)]
    assert all(200.0 <= v <= 300.0 for v in values)
    assert all(round(v, 1) == v for v in values)
    assert len(set(values)) > 100  # uniform random, not a pattern


def test_a_meter_buffers_while_the_link_is_down_and_queues_while_it_is_up() -> None:
    async def scenario() -> None:
        meter = Meter("METER-001", "A", EdgeConfig(seed=2))
        timestamp = now_second()

        meter.link_up = False
        meter.tick(timestamp)
        assert len(meter.buffer) == 1 and meter.outbound.empty()
        assert meter.buffer.peek_oldest().delayed is True

        meter.link_up = True
        meter.tick(timestamp + timedelta(seconds=1))
        assert meter.outbound.qsize() == 1
        assert meter.drain_outbound()[0].delayed is False

        # A stopped meter produces nothing at all.
        meter.stop()
        meter.tick(timestamp + timedelta(seconds=2))
        assert meter.outbound.empty()

    asyncio.run(scenario())


def test_controls_do_what_they_say() -> None:
    config = EdgeConfig()
    meter = Meter("METER-001", "A", config)

    assert apply_control(meter, "stop", {})["ok"] and meter.running is False
    assert apply_control(meter, "start", {})["ok"] and meter.running is True

    apply_control(meter, "simulate_outage", {"enabled": True})
    assert meter.outage is True
    apply_control(meter, "simulate_outage", {"enabled": False})
    assert meter.outage is False

    assert apply_control(meter, "request_migration", {"to_mode": "pq_only"})["ok"]
    assert meter.target_mode == CryptoMode.pq_only

    # Force legacy pins the meter to classical and blocks a migration request.
    apply_control(meter, "force_legacy", {"enabled": True})
    assert meter.effective_target() == CryptoMode.classical
    assert apply_control(meter, "request_migration", {"to_mode": "hybrid"})["ok"] is False
    apply_control(meter, "force_legacy", {"enabled": False})

    assert apply_control(meter, "simulate_mlkem_failure", {"reason": "handshake_timeout"})["ok"]
    assert meter.take_kem_failure() == "handshake_timeout"
    assert meter.take_kem_failure() is None  # one shot only

    assert apply_control(meter, "nonsense", {})["ok"] is False


def test_offered_modes_follow_the_ladder() -> None:
    meter = Meter("METER-001", "A", EdgeConfig())
    assert meter.offered_modes() == ["classical"]
    meter.target_mode = CryptoMode.hybrid
    assert meter.offered_modes() == ["classical", "hybrid"]
    meter.target_mode = CryptoMode.pq_only
    assert meter.offered_modes() == ["classical", "hybrid", "pq_only"]


def test_the_terminal_accepts_short_targets() -> None:
    ids = [f"METER-{i:03d}" for i in range(1, 16)]
    assert resolve_device_id("3", ids) == "METER-003"
    assert resolve_device_id("meter-012", ids) == "METER-012"

    targets, command, params = parse_cli("migrate 4 hybrid", ids)
    assert targets == ["METER-004"] and command == "request_migration" and params == {"to_mode": "hybrid"}

    targets, command, params = parse_cli("outage all off", ids)
    assert len(targets) == 15 and command == "simulate_outage" and params == {"enabled": False}

    targets, command, _ = parse_cli("rollback 7", ids)
    assert command == "request_migration"
    assert parse_cli("   ", ids) is None
