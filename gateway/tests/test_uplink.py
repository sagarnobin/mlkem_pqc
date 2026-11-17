import asyncio

from pqc_common.models import Batch

from gateway.config import GatewayConfig
from gateway.uplink import Uplink


def test_new_batches_wait_behind_reconnect_replay() -> None:
    async def scenario() -> None:
        uplink = Uplink(GatewayConfig(uplink_buffer_batches=10), state=None, identity=None)
        uplink._channel = object()
        uplink.buffer.extend(
            [
                Batch(gateway_id="GATEWAY", sequence=1, replayed=True),
                Batch(gateway_id="GATEWAY", sequence=2, replayed=True),
            ]
        )
        first_send_started = asyncio.Event()
        release_first_send = asyncio.Event()
        sent_sequences = []

        async def send(_channel, _session, message):
            sent_sequences.append(message["sequence"])
            if len(sent_sequences) == 1:
                first_send_started.set()
                await release_first_send.wait()

        uplink._send = send
        replay = asyncio.create_task(uplink._flush())
        await first_send_started.wait()

        await uplink.submit(Batch(gateway_id="GATEWAY", sequence=3))
        assert [batch.sequence for batch in uplink.buffer] == [1, 2, 3]
        assert uplink.connected is False

        release_first_send.set()
        assert await replay
        assert sent_sequences == [1, 2, 3]
        assert not uplink.buffer

    asyncio.run(scenario())


def _secure_pair(tmp_path):
    """An uplink with a live ML-KEM session to an in-memory cloud."""
    from pqc_common.crypto import ensure_pki, load_identity
    from pqc_common.models import CryptoMode, modes_up_to
    from pqc_common.protocol import client_handshake, memory_channel_pair, server_handshake

    ensure_pki(tmp_path, ["GATEWAY", "FASTAPI"])

    async def connect():
        client_channel, server_channel = memory_channel_pair()
        client, server = await asyncio.gather(
            client_handshake(
                client_channel, load_identity(tmp_path, "GATEWAY"), client_id="GATEWAY",
                firmware_version="gateway-0.1.0", target_mode=CryptoMode.pq_only,
                modes_offered=modes_up_to(CryptoMode.pq_only), server_name="FASTAPI",
            ),
            server_handshake(server_channel, load_identity(tmp_path, "FASTAPI"),
                             choose_mode=lambda offered, preferred, client_id: (CryptoMode(preferred), None)),
        )
        return client_channel, server_channel, client.session, server.session

    return connect


def test_the_uplink_renews_its_own_session_keys(tmp_path) -> None:
    async def scenario() -> None:
        from pqc_common.models import RenewalTrigger
        from pqc_common.protocol import server_rekey
        from pqc_common.protocol.messages import COMMAND, REKEY_INIT

        from gateway.state import GatewayState

        client_channel, server_channel, client_session, server_session = await _secure_pair(tmp_path)()
        config = GatewayConfig()
        state = GatewayState(config)
        uplink = Uplink(config, state, identity=None)
        uplink._channel, uplink._session, uplink.connected = client_channel, client_session, True
        receiver = asyncio.create_task(uplink._receive(client_channel, client_session))

        async def cloud() -> list[str]:
            """Answer renewals, and ask for one the way the dashboard's button does."""
            await server_session.send(server_channel, {"type": COMMAND, "target": "all", "command": "renew_keys"})
            seen = []
            while len(seen) < 3:
                message = await server_session.recv(server_channel)
                seen.append(message["type"])
                if message["type"] == REKEY_INIT:
                    await server_rekey(server_channel, server_session, message)
            return seen

        cloud_task = asyncio.create_task(cloud())
        assert await uplink.renew_keys(RenewalTrigger.scheduled)  # the hourly timer firing
        await uplink.submit(Batch(gateway_id="GATEWAY", sequence=1))  # new keys carry batches
        seen = await asyncio.wait_for(cloud_task, 10)

        assert sorted(seen) == ["batch", REKEY_INIT, REKEY_INIT]
        assert client_session.renewals == server_session.renewals == 2
        triggers = sorted(r.triggered_by.value for r in state.build_batch(1).key_renewals)
        assert triggers == ["operator", "scheduled"]
        receiver.cancel()
        await asyncio.gather(receiver, return_exceptions=True)

    asyncio.run(scenario())


def test_a_plain_uplink_has_nothing_to_renew() -> None:
    async def scenario() -> None:
        from pqc_common.models import RenewalTrigger

        uplink = Uplink(GatewayConfig(), state=None, identity=None)
        uplink._channel, uplink.connected = object(), True
        assert await uplink.renew_keys(RenewalTrigger.operator) is False

    asyncio.run(scenario())
