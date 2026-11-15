"""Framing. One JSON object per frame, over TCP, a WebSocket, or memory in tests.

Meter to gateway is TCP with a 4-byte big-endian length in front of each frame, because
a 1,184-byte ML-KEM public key does not fit a line-based protocol comfortably. Gateway
to FastAPI is a WebSocket, which frames for us. Both look the same to the handshake code.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Protocol

MAX_FRAME_BYTES = 1 << 20
LENGTH_BYTES = 4


class ProtocolError(Exception):
    """The peer sent something the protocol does not allow."""


class ChannelClosed(ProtocolError):
    """The peer went away."""


def canon(message: dict) -> bytes:
    """Deterministic bytes for a message, so both sides hash the transcript identically."""
    return json.dumps(message, sort_keys=True, separators=(",", ":")).encode()


class Channel(Protocol):
    """A two-way stream of JSON objects."""

    peer: str

    async def send(self, message: dict) -> None: ...

    async def recv(self) -> dict: ...

    async def close(self) -> None: ...


def _decode(raw: Any) -> dict:
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode()
    try:
        message = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ProtocolError("frame is not JSON") from exc
    if not isinstance(message, dict) or "type" not in message:
        raise ProtocolError("frame is not a message object with a type")
    return message


class TcpChannel:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, peer: str = "") -> None:
        self._reader = reader
        self._writer = writer
        self.peer = peer or str(writer.get_extra_info("peername"))

    async def send(self, message: dict) -> None:
        payload = json.dumps(message, separators=(",", ":")).encode()
        if len(payload) > MAX_FRAME_BYTES:
            raise ProtocolError(f"frame of {len(payload)} bytes exceeds the {MAX_FRAME_BYTES} byte limit")
        try:
            self._writer.write(len(payload).to_bytes(LENGTH_BYTES, "big") + payload)
            await self._writer.drain()
        except (ConnectionError, OSError) as exc:
            raise ChannelClosed(f"send to {self.peer} failed: {exc}") from exc

    async def recv(self) -> dict:
        try:
            header = await self._reader.readexactly(LENGTH_BYTES)
            size = int.from_bytes(header, "big")
            if size == 0 or size > MAX_FRAME_BYTES:
                raise ProtocolError(f"frame length {size} is out of range")
            payload = await self._reader.readexactly(size)
        except asyncio.IncompleteReadError as exc:
            raise ChannelClosed(f"{self.peer} closed the connection") from exc
        except (ConnectionError, OSError) as exc:
            raise ChannelClosed(f"read from {self.peer} failed: {exc}") from exc
        return _decode(payload)

    async def close(self) -> None:
        try:
            self._writer.close()
            await self._writer.wait_closed()
        except (ConnectionError, OSError):
            pass


class WebSocketChannel:
    """Wraps a `websockets` connection. Duck-typed, so the server and client both fit."""

    def __init__(self, socket: Any, peer: str = "websocket") -> None:
        self._socket = socket
        self.peer = peer

    async def send(self, message: dict) -> None:
        try:
            await self._socket.send(json.dumps(message, separators=(",", ":")))
        except Exception as exc:
            raise ChannelClosed(f"send to {self.peer} failed: {type(exc).__name__}") from exc

    async def recv(self) -> dict:
        try:
            raw = await self._socket.recv()
        except Exception as exc:
            raise ChannelClosed(f"{self.peer} closed the connection: {type(exc).__name__}") from exc
        return _decode(raw)

    async def close(self) -> None:
        try:
            await self._socket.close()
        except Exception:
            pass


class MemoryChannel:
    """Half of an in-process pair. Used by the tests to run a real handshake without sockets."""

    def __init__(self, inbox: asyncio.Queue, outbox: asyncio.Queue, peer: str) -> None:
        self._inbox = inbox
        self._outbox = outbox
        self.peer = peer
        self._closed = False

    async def send(self, message: dict) -> None:
        if self._closed:
            raise ChannelClosed("channel is closed")
        await self._outbox.put(_decode(canon(message)))  # copy, and validate the shape

    async def recv(self) -> dict:
        message = await self._inbox.get()
        if message is None:
            raise ChannelClosed("peer closed the channel")
        return message

    async def close(self) -> None:
        self._closed = True
        await self._outbox.put(None)


def memory_channel_pair() -> tuple[MemoryChannel, MemoryChannel]:
    to_server: asyncio.Queue = asyncio.Queue()
    to_client: asyncio.Queue = asyncio.Queue()
    return (
        MemoryChannel(to_client, to_server, peer="server"),
        MemoryChannel(to_server, to_client, peer="client"),
    )


class FrameReader:
    """Reads frames with a timeout without losing the one that arrives late.

    A link has to do two things at once: answer the peer, and send its own readings on a
    timer. `next()` waits up to `timeout` and returns None if nothing arrived, keeping the
    pending read alive so no frame is dropped.
    """

    def __init__(self, channel: Channel) -> None:
        self._channel = channel
        self._task: asyncio.Task | None = None

    @staticmethod
    def _consume(task: asyncio.Task) -> None:
        """Read the task's exception so asyncio does not report it as unretrieved.

        A reader can be torn down while a read is still pending, in which case nobody is
        left to await it. Awaiting it elsewhere still raises, so nothing is swallowed.
        """
        if not task.cancelled():
            task.exception()

    async def next(self, timeout: float | None = None) -> dict | None:
        if self._task is None:
            self._task = asyncio.ensure_future(self._channel.recv())
            self._task.add_done_callback(self._consume)
        try:
            frame = await asyncio.wait_for(asyncio.shield(self._task), timeout)
        except asyncio.TimeoutError:
            return None
        except BaseException:
            self._task = None
            raise
        self._task = None
        return frame

    async def aclose(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
