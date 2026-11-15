"""Policy decisions and the checks a reading has to pass."""
from __future__ import annotations

from datetime import timedelta

from pqc_common.models import CryptoMode
from pqc_common.protocol import Reason
from pqc_common.timeutil import iso_second, now_second

from gateway.policy import Policy
from gateway.validation import SeenTimestamps, validate_reading


def test_default_policy_takes_what_the_meter_asks_for() -> None:
    policy = Policy()
    assert policy.choose(["classical"], "classical", "METER-001") == (CryptoMode.classical, None)
    assert policy.choose(["classical", "hybrid"], "hybrid", "METER-001") == (CryptoMode.hybrid, None)
    assert policy.choose(["classical", "hybrid", "pq_only"], "pq_only", "METER-001")[0] == CryptoMode.pq_only


def test_a_pq_floor_refuses_a_classical_only_meter() -> None:
    policy = Policy(min_required_mode=CryptoMode.hybrid)
    assert policy.choose(["classical"], "classical", "METER-009") == (None, Reason.POLICY_REQUIRES_PQ)
    # A capable meter asking for classical is lifted to the lowest mode the policy allows.
    assert policy.choose(["classical", "hybrid", "pq_only"], "classical", "METER-001")[0] == CryptoMode.pq_only


def test_refusing_fallback_only_bites_a_meter_that_was_protected() -> None:
    policy = Policy(allow_classical_fallback=False)
    assert policy.choose(["classical"], "classical", "METER-001", last_mode=None)[0] == CryptoMode.classical
    mode, reason = policy.choose(["classical"], "classical", "METER-001", last_mode=CryptoMode.pq_only)
    assert mode is None and reason == Reason.CLASSICAL_NOT_ALLOWED


def test_refusing_classical_only_meters() -> None:
    policy = Policy(allow_classical_only_meters=False)
    assert policy.choose(["classical"], "classical", "METER-015") == (None, Reason.CLASSICAL_NOT_ALLOWED)


def test_policy_update_records_who_changed_it() -> None:
    policy = Policy()
    changed = policy.update({"min_required_mode": "hybrid", "unknown_field": 1}, set_by="dashboard")
    assert changed == {"min_required_mode": "hybrid"}
    assert policy.min_required_mode == CryptoMode.hybrid
    assert policy.set_by == "dashboard"
    assert policy.snapshot()["min_required_mode"] == "hybrid"


def _record(**overrides) -> dict:
    base = {"sensor_id": "METER-001", "timestamp": iso_second(now_second()), "value": 247.3, "delayed": False}
    base.update(overrides)
    return base


def _validate(record: dict, seen: SeenTimestamps | None = None):
    return validate_reading(
        record,
        device_id="METER-001",
        now=now_second(),
        seen=seen or SeenTimestamps(100),
        value_min=200.0,
        value_max=300.0,
        max_clock_skew=5.0,
        max_age=3660.0,
    )


def test_a_good_reading_passes() -> None:
    reading, reason = _validate(_record())
    assert reason is None
    assert reading.value == 247.3 and reading.sensor_id == "METER-001"


def test_a_value_outside_the_range_is_refused() -> None:
    assert _validate(_record(value=1204.8))[1] == Reason.VALUE_OUT_OF_RANGE
    assert _validate(_record(value=199.9))[1] == Reason.VALUE_OUT_OF_RANGE


def test_a_meter_cannot_claim_another_meters_id() -> None:
    assert _validate(_record(sensor_id="METER-002"))[1] == Reason.WRONG_SENSOR_ID


def test_timestamps_from_the_future_or_the_distant_past_are_refused() -> None:
    ahead = iso_second(now_second() + timedelta(seconds=30))
    behind = iso_second(now_second() - timedelta(hours=3))
    assert _validate(_record(timestamp=ahead))[1] == Reason.TIMESTAMP_OUT_OF_RANGE
    assert _validate(_record(timestamp=behind))[1] == Reason.TIMESTAMP_OUT_OF_RANGE


def test_the_same_second_twice_is_refused() -> None:
    seen = SeenTimestamps(100)
    assert _validate(_record(), seen)[1] is None
    assert _validate(_record(), seen)[1] == Reason.DUPLICATE_READING


def test_a_buffered_reading_from_half_an_hour_ago_is_accepted() -> None:
    old = iso_second(now_second() - timedelta(minutes=30))
    reading, reason = _validate(_record(timestamp=old, delayed=True))
    assert reason is None and reading.delayed is True
