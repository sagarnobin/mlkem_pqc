"""Turning the raw shared secrets into session keys.

Classical takes X25519 alone, pure ML-KEM takes the KEM secret alone, and hybrid feeds
both into the same HKDF, in that order. Hybrid is therefore at least as strong as either
part: breaking one of the two still leaves the other inside the input key material.
"""
from __future__ import annotations

from dataclasses import dataclass

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from pqc_common.crypto.aead import KEY_BYTES, NONCE_PREFIX_BYTES, RecordCipher

HKDF_INFO_PREFIX = b"pqc-edge/v1"
_DERIVED_BYTES = 2 * KEY_BYTES + 2 * NONCE_PREFIX_BYTES


@dataclass(frozen=True)
class SessionKeys:
    client_to_server: RecordCipher
    server_to_client: RecordCipher


def x25519_keypair() -> tuple[X25519PrivateKey, bytes]:
    private = X25519PrivateKey.generate()
    return private, private.public_key().public_bytes_raw()


def x25519_exchange(private: X25519PrivateKey, peer_public: bytes) -> bytes:
    return private.exchange(X25519PublicKey.from_public_bytes(peer_public))


def derive_session_keys(
    secrets: list[bytes],
    *,
    nonce_client: bytes,
    nonce_server: bytes,
    mode: str,
    session_id: str,
) -> SessionKeys:
    """Derive both directions from the mode's secrets. Order of `secrets` is part of the contract."""
    if not secrets:
        raise ValueError("no shared secret to derive from")
    material = HKDF(
        algorithm=hashes.SHA256(),
        length=_DERIVED_BYTES,
        salt=nonce_client + nonce_server,
        info=b"|".join([HKDF_INFO_PREFIX, mode.encode(), session_id.encode()]),
    ).derive(b"".join(secrets))

    cut = [KEY_BYTES, KEY_BYTES, NONCE_PREFIX_BYTES, NONCE_PREFIX_BYTES]
    parts, start = [], 0
    for size in cut:
        parts.append(material[start : start + size])
        start += size
    key_cs, key_sc, prefix_cs, prefix_sc = parts
    return SessionKeys(
        client_to_server=RecordCipher(key_cs, prefix_cs, "client->server"),
        server_to_client=RecordCipher(key_sc, prefix_sc, "server->client"),
    )
