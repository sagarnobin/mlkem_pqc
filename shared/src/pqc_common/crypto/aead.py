"""The record layer: AES-256-GCM with a counter on every record.

One cipher per direction, so the two sides can never reuse a nonce. The nonce is a
4-byte per-direction prefix from the key schedule plus the 8-byte record counter, and
the counter is also in the additional data, so a record cannot be replayed in the other
direction or at another position.
"""
from __future__ import annotations

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEY_BYTES = 32
NONCE_PREFIX_BYTES = 4
COUNTER_BYTES = 8
MAX_COUNTER = (1 << (COUNTER_BYTES * 8)) - 1


class RecordError(Exception):
    """A record failed to decrypt or authenticate."""


class RecordCipher:
    def __init__(self, key: bytes, nonce_prefix: bytes, label: str) -> None:
        if len(key) != KEY_BYTES:
            raise ValueError(f"key must be {KEY_BYTES} bytes")
        if len(nonce_prefix) != NONCE_PREFIX_BYTES:
            raise ValueError(f"nonce prefix must be {NONCE_PREFIX_BYTES} bytes")
        self._aead = AESGCM(key)
        self._prefix = nonce_prefix
        self.label = label  # e.g. "client->server", for error messages only

    def _nonce(self, counter: int) -> bytes:
        if not 0 <= counter <= MAX_COUNTER:
            raise ValueError("record counter out of range")
        return self._prefix + counter.to_bytes(COUNTER_BYTES, "big")

    def seal(self, counter: int, aad: bytes, plaintext: bytes) -> bytes:
        return self._aead.encrypt(self._nonce(counter), plaintext, aad)

    def open(self, counter: int, aad: bytes, ciphertext: bytes) -> bytes:
        try:
            return self._aead.decrypt(self._nonce(counter), ciphertext, aad)
        except InvalidTag as exc:
            raise RecordError(f"record {counter} on {self.label} failed authentication") from exc
