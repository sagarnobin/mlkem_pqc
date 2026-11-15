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
