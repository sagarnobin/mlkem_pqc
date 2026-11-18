"""The handshake, in all three modes, plus the attacks it is supposed to notice."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from pqc_common.crypto import ensure_pki, load_identity
from pqc_common.models import CryptoMode, modes_up_to
from pqc_common.protocol import (
    HandshakeFailed,
    ProtocolError,
    Reason,
    RecordError,
    client_handshake,
    client_rekey,
    memory_channel_pair,
    server_handshake,
    server_rekey,
)
from pqc_common.protocol.messages import CLIENT_HELLO, REKEY_INIT

METER = "METER-001"
GATEWAY = "GATEWAY"


@pytest.fixture(scope="module")
def pki(tmp_path_factory) -> Path:
    root = tmp_path_factory.mktemp("pki")
    ensure_pki(root, [METER, GATEWAY, "METER-002"])
    return root


def accept_preferred(offered, preferred, client_id):
    return CryptoMode(preferred), None


async def _pair(pki: Path, mode: CryptoMode, **client_kwargs):
    client_channel, server_channel = memory_channel_pair()
    client = asyncio.create_task(
        client_handshake(
            client_channel,
            load_identity(pki, METER),
            client_id=METER,
            firmware_version="1.4.2",
            target_mode=mode,
            modes_offered=modes_up_to(mode),
            server_name=GATEWAY,
            **client_kwargs,
        )
    )
    server = asyncio.create_task(
        server_handshake(server_channel, load_identity(pki, GATEWAY), choose_mode=accept_preferred)
    )
    return client, server, client_channel, server_channel


@pytest.mark.parametrize("mode", [CryptoMode.classical, CryptoMode.hybrid, CryptoMode.pq_only])
def test_handshake_agrees_and_carries_data(pki: Path, mode: CryptoMode) -> None:
    async def scenario() -> None:
        client, server, client_channel, server_channel = await _pair(pki, mode)
        client_out, server_out = await asyncio.gather(client, server)

        assert client_out.mode_agreed == server_out.mode_agreed == mode
        assert client_out.session_id == server_out.session_id
        assert server_out.peer_id == METER
        assert server_out.peer_firmware == "1.4.2"
        # Both ends derived the same keys, which is what the confirm exchange proved.
        assert client_out.session.transcript == server_out.session.transcript

        await client_out.session.send(client_channel, {"type": "readings", "records": []})
        assert (await server_out.session.recv(server_channel))["type"] == "readings"

    asyncio.run(scenario())


def test_rekey_renews_keys_and_resets_counters(pki: Path) -> None:
    async def scenario() -> None:
        client, server, client_channel, server_channel = await _pair(pki, CryptoMode.hybrid)
        client_out, server_out = await asyncio.gather(client, server)

        await client_out.session.send(client_channel, {"type": "heartbeat"})
        await server_out.session.recv(server_channel)
        assert client_out.session.send_counter == 1  # the confirm, then the heartbeat

        async def server_side() -> None:
            request = await server_out.session.recv(server_channel)
            assert request["type"] == REKEY_INIT
            await server_rekey(server_channel, server_out.session, request)

        await asyncio.gather(client_rekey(client_channel, client_out.session), server_side())
        assert client_out.session.renewals == server_out.session.renewals == 1

        # New keys, counters back to zero, and the two sides still understand each other.
        await client_out.session.send(client_channel, {"type": "heartbeat"})
        assert (await server_out.session.recv(server_channel))["type"] == "heartbeat"
        assert client_out.session.send_counter == 0
        assert client_out.session.records_sent == 4  # lifetime count keeps running

    asyncio.run(scenario())


def test_simulated_mlkem_failure_is_reported_to_both_sides(pki: Path) -> None:
    async def scenario() -> None:
        client, server, *_ = await _pair(pki, CryptoMode.pq_only, fail_kem_reason="simulated_mlkem_failure")
        client_error, server_error = await asyncio.gather(client, server, return_exceptions=True)

        assert isinstance(client_error, HandshakeFailed)
        assert isinstance(server_error, HandshakeFailed)
        assert client_error.reason == server_error.reason == "simulated_mlkem_failure"
        # The gateway learned which meter it was, so it can log the event.
        assert server_error.peer_id == METER
        assert server_error.mode_agreed == CryptoMode.pq_only

    asyncio.run(scenario())


def test_policy_refusal_reaches_the_meter(pki: Path) -> None:
    async def scenario() -> None:
        client_channel, server_channel = memory_channel_pair()
        client = asyncio.create_task(
            client_handshake(
                client_channel,
                load_identity(pki, METER),
                client_id=METER,
                firmware_version="1.4.2",
                target_mode=CryptoMode.classical,
                modes_offered=["classical"],
                server_name=GATEWAY,
            )
        )
        server = asyncio.create_task(
            server_handshake(
                server_channel,
                load_identity(pki, GATEWAY),
                choose_mode=lambda *_: (None, Reason.CLASSICAL_NOT_ALLOWED),
            )
        )
        client_error, server_error = await asyncio.gather(client, server, return_exceptions=True)
        assert isinstance(client_error, HandshakeFailed)
        assert client_error.reason == Reason.CLASSICAL_NOT_ALLOWED
        assert isinstance(server_error, HandshakeFailed)

    asyncio.run(scenario())


def test_editing_the_offered_modes_breaks_the_signature(pki: Path) -> None:
    """The downgrade defence: the signature covers the list of modes the meter offered."""

    async def scenario() -> None:
        client_channel, server_channel = memory_channel_pair()
        relay_in, relay_out = memory_channel_pair()

        async def tamper() -> None:
            # Sit between the two and strip hybrid and pq_only out of the client's hello.
            first = await server_channel.recv()
            if first.get("type") == CLIENT_HELLO:
                first["modes_offered"] = ["classical"]
                first["preferred_mode"] = "classical"
            await relay_out.send(first)
            async def pump(src, dst):
                while True:
                    dst_message = await src.recv()
                    await dst.send(dst_message)
            await asyncio.gather(pump(server_channel, relay_out), pump(relay_out, server_channel))

        client = asyncio.create_task(
            client_handshake(
                client_channel,
                load_identity(pki, METER),
                client_id=METER,
                firmware_version="1.4.2",
                target_mode=CryptoMode.pq_only,
                modes_offered=modes_up_to(CryptoMode.pq_only),
                server_name=GATEWAY,
                timeout=3,
            )
        )
        server = asyncio.create_task(
            server_handshake(relay_in, load_identity(pki, GATEWAY), choose_mode=accept_preferred, timeout=3)
        )
        relay = asyncio.create_task(tamper())
        results = await asyncio.gather(client, server, return_exceptions=True)
        relay.cancel()

        # The meter refuses: either the mode it never offered, or a signature over a transcript
        # that no longer matches what it sent.
        failure = results[0]
        assert isinstance(failure, HandshakeFailed)
        assert failure.reason in (Reason.DOWNGRADE_DETECTED, Reason.SIGNATURE_INVALID)

    asyncio.run(scenario())


def test_a_replayed_record_is_rejected(pki: Path) -> None:
    async def scenario() -> None:
        client, server, client_channel, server_channel = await _pair(pki, CryptoMode.pq_only)
        client_out, server_out = await asyncio.gather(client, server)

        frame = client_out.session.pack({"type": "heartbeat"})
        assert server_out.session.unpack(frame)["type"] == "heartbeat"
        with pytest.raises(ProtocolError):
            server_out.session.unpack(frame)  # same counter twice

    asyncio.run(scenario())


def test_a_tampered_record_fails_authentication(pki: Path) -> None:
    async def scenario() -> None:
        client, server, *_ = await _pair(pki, CryptoMode.hybrid)
        client_out, server_out = await asyncio.gather(client, server)

        frame = client_out.session.pack({"type": "readings", "records": []})
        flipped = bytearray(__import__("base64").b64decode(frame["ct"]))
        flipped[0] ^= 0x01
        frame["ct"] = __import__("base64").b64encode(bytes(flipped)).decode()
        with pytest.raises(RecordError):
            server_out.session.unpack(frame)

    asyncio.run(scenario())


def test_a_certificate_from_another_meter_is_refused(pki: Path) -> None:
    async def scenario() -> None:
        client_channel, server_channel = memory_channel_pair()
        client = asyncio.create_task(
            client_handshake(
                client_channel,
                load_identity(pki, "METER-002"),  # the wrong key for the ID it claims
                client_id=METER,
                firmware_version="1.4.2",
                target_mode=CryptoMode.classical,
                modes_offered=["classical"],
                server_name=GATEWAY,
                timeout=3,
            )
        )
        server = asyncio.create_task(
            server_handshake(server_channel, load_identity(pki, GATEWAY), choose_mode=accept_preferred, timeout=3)
        )
        results = await asyncio.gather(client, server, return_exceptions=True)
        assert isinstance(results[1], HandshakeFailed)
        assert results[1].reason == Reason.CERTIFICATE_INVALID

    asyncio.run(scenario())


def test_server_records_sent_during_a_rekey_still_open(pki: Path) -> None:
    """Another task sending while the server renews must not wedge a record between the
    CONFIRM and the key switch: the client would try it with the wrong keys."""
    async def scenario() -> None:
        from pqc_common.protocol import finish_rekey, start_rekey
        from pqc_common.protocol.messages import REKEY_CONFIRM

        client, server, client_channel, server_channel = await _pair(pki, CryptoMode.pq_only)
        client_out, server_out = await asyncio.gather(client, server)

        payload, pending = start_rekey(client_out.session)
        await client_out.session.send(client_channel, payload)
        request = await server_out.session.recv(server_channel)
        await asyncio.gather(
            server_rekey(server_channel, server_out.session, request),
            *(server_out.session.send(server_channel, {"type": "heartbeat"}) for _ in range(5)),
        )

        kinds = []
        for _ in range(6):
            message = await client_out.session.recv(client_channel)
            if message["type"] == REKEY_CONFIRM:
                finish_rekey(client_out.session, pending, message)
            kinds.append(message["type"])
        assert kinds.count(REKEY_CONFIRM) == 1 and kinds.count("heartbeat") == 5

    asyncio.run(scenario())
