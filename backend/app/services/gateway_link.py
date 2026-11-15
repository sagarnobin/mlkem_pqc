"""The live connection to the gateway.

The gateway opens a WebSocket to FastAPI (built in the WebSocket step). That code will call
attach() when the gateway connects and detach() when it disconnects. Until then nothing is
attached, so every command answers "gateway not connected".
"""
from typing import Any, Protocol


class GatewayNotConnected(Exception):
    pass


class _JsonSocket(Protocol):
    async def send_json(self, data: Any) -> None: ...


class GatewayLink:
    def __init__(self) -> None:
        self._socket: _JsonSocket | None = None

    @property
    def connected(self) -> bool:
        return self._socket is not None

    def attach(self, socket: _JsonSocket) -> None:
        self._socket = socket

    def detach(self, socket: _JsonSocket | None = None) -> None:
        if socket is None or self._socket is socket:
            self._socket = None

    async def send(self, message: dict[str, Any]) -> None:
        if self._socket is None:
            raise GatewayNotConnected()
        await self._socket.send_json(message)


gateway_link = GatewayLink()  # one gateway, so one shared link