"""An established session: encrypted records with a counter, and key renewal.

Every record carries its counter inside the AES-GCM additional data and inside the nonce,
and the receiver insists the counter is exactly the next one. A replayed record, a
reordered record or a dropped record is therefore detected rather than silently accepted.
"""
from __future__ import annotations

import asyncio
import base64
import json

from pqc_common.crypto.aead import RecordError
from pqc_common.crypto.keyschedule import SessionKeys
from pqc_common.models.enums import CryptoMode
from pqc_common.protocol.frames import Channel, ProtocolError, canon
from pqc_common.protocol.messages import RECORD

_AAD_PREFIX = b"pqc-edge/v1/record"
_CLIENT_TO_SERVER = b"\x01"
_SERVER_TO_CLIENT = b"\x02"


class SecureSession:
    """Both ends hold one of these. `role` decides which direction key it sends with."""

    def __init__(
        self,
        *,
        session_id: str,
        mode: CryptoMode,
        keys: SessionKeys,
        role: str,
        local_id: str,
        peer_id: str,
        transcript: bytes,
    ) -> None:
        if role not in ("client", "server"):
            raise ValueError("role must be client or server")
        self.session_id = session_id
        self.mode = CryptoMode(mode)
        self.role = role
        self.local_id = local_id
        self.peer_id = peer_id
        self.transcript = transcript
        self.records_sent = 0
        self.records_received = 0
        self.renewals = 0
        # Two tasks can share a session (readings up, commands down). The lock keeps the
        # counter and the write in step, so records never leave in the wrong order.
        self._send_lock = asyncio.Lock()
        self._install(keys)

    def _install(self, keys: SessionKeys) -> None:
        if self.role == "client":
            self._send_cipher = keys.client_to_server
            self._recv_cipher = keys.server_to_client
            self._send_direction = _CLIENT_TO_SERVER
            self._recv_direction = _SERVER_TO_CLIENT
        else:
            self._send_cipher = keys.server_to_client
            self._recv_cipher = keys.client_to_server
            self._send_direction = _SERVER_TO_CLIENT
            self._recv_direction = _CLIENT_TO_SERVER
        self._send_counter = -1
        self._recv_counter = -1

    def install_new_keys(self, keys: SessionKeys) -> None:
        """After a key renewal: new keys, counters back to zero, old keys dropped."""
        self._install(keys)
        self.renewals += 1

    @property
    def send_counter(self) -> int:
        """Counter of the last record sent. -1 before the first, and after a renewal."""
        return self._send_counter

    @property
    def recv_counter(self) -> int:
        return self._recv_counter

    def _aad(self, direction: bytes, counter: int) -> bytes:
        return b"|".join([_AAD_PREFIX, direction, self.session_id.encode(), str(counter).encode()])

    def pack(self, payload: dict) -> dict:
        counter = self._send_counter + 1
        sealed = self._send_cipher.seal(counter, self._aad(self._send_direction, counter), canon(payload))
        self._send_counter = counter
        self.records_sent += 1
        return {"type": RECORD, "n": counter, "ct": base64.b64encode(sealed).decode()}

    def unpack(self, frame: dict) -> dict:
        if frame.get("type") != RECORD:
            raise ProtocolError(f"expected an encrypted record, got {frame.get('type')!r}")
        counter = frame.get("n")
        if not isinstance(counter, int):
            raise ProtocolError("record has no counter")
        expected = self._recv_counter + 1
        if counter != expected:
            raise ProtocolError(f"record counter {counter} is not the expected {expected}")
        try:
            sealed = base64.b64decode(frame["ct"], validate=True)
        except Exception as exc:
            raise ProtocolError("record ciphertext is not base64") from exc
        plaintext = self._recv_cipher.open(counter, self._aad(self._recv_direction, counter), sealed)
        self._recv_counter = counter
        self.records_received += 1
        payload = json.loads(plaintext)
        if not isinstance(payload, dict) or "type" not in payload:
            raise ProtocolError("record payload is not a message object")
        return payload

    async def send(self, channel: Channel, payload: dict) -> None:
        async with self._send_lock:
            await channel.send(self.pack(payload))

    async def send_then_install(self, channel: Channel, payload: dict, keys: SessionKeys) -> None:
        """Send one last record under the old keys, then switch to new ones.

        Both happen under the send lock, so no other task can slip a record in between
        that the peer would try to open with the wrong keys or counter.
        """
        async with self._send_lock:
            await channel.send(self.pack(payload))
            self.install_new_keys(keys)

    async def recv(self, channel: Channel) -> dict:
        return self.unpack(await channel.recv())


__all__ = ["RecordError", "SecureSession"]
