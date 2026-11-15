"""ML-KEM-768 key encapsulation, behind one interface so the algorithm can be swapped.

Two real backends, neither of them a mock:

  liboqs    the library the spec suggests. Used when the ``oqs`` module imports and has
            ML-KEM-768 enabled. It has no PyPI wheel: it builds liboqs from source on
            first import, so it needs cmake and a C compiler.
  kyber-py  pure-Python FIPS 203. Installs with pip alone, same key and ciphertext sizes.

Set PQC_KEM_BACKEND=liboqs or PQC_KEM_BACKEND=kyber-py to choose explicitly; the default
prefers liboqs and falls back without complaining.
"""
from __future__ import annotations

import os
from typing import Protocol, runtime_checkable

ALGORITHM = "ML-KEM-768"
PUBLIC_KEY_BYTES = 1184
CIPHERTEXT_BYTES = 1088
SHARED_SECRET_BYTES = 32


@runtime_checkable
class KemBackend(Protocol):
    """What the rest of the system needs from a key encapsulation mechanism."""

    name: str

    def generate_keypair(self) -> tuple[bytes, bytes]:
        """Return (public_key, secret_key) for one handshake. Never reused."""

    def encapsulate(self, public_key: bytes) -> tuple[bytes, bytes]:
        """Return (ciphertext, shared_secret) for the holder of public_key."""

    def decapsulate(self, secret_key: bytes, ciphertext: bytes) -> bytes:
        """Recover the shared secret from the ciphertext."""


class LiboqsBackend:
    name = "liboqs"

    def __init__(self) -> None:
        import oqs  # raises ImportError, or builds liboqs on first import

        if ALGORITHM not in oqs.get_enabled_kem_mechanisms():
            raise RuntimeError(f"liboqs is installed but has no {ALGORITHM}")
        self._oqs = oqs

    def generate_keypair(self) -> tuple[bytes, bytes]:
        with self._oqs.KeyEncapsulation(ALGORITHM) as kem:
            public_key = kem.generate_keypair()
            return bytes(public_key), bytes(kem.export_secret_key())

    def encapsulate(self, public_key: bytes) -> tuple[bytes, bytes]:
        with self._oqs.KeyEncapsulation(ALGORITHM) as kem:
            ciphertext, shared = kem.encap_secret(public_key)
            return bytes(ciphertext), bytes(shared)

    def decapsulate(self, secret_key: bytes, ciphertext: bytes) -> bytes:
        with self._oqs.KeyEncapsulation(ALGORITHM, secret_key) as kem:
            return bytes(kem.decap_secret(ciphertext))


class KyberPyBackend:
    name = "kyber-py"

    def __init__(self) -> None:
        from kyber_py.ml_kem import ML_KEM_768

        self._kem = ML_KEM_768

    def generate_keypair(self) -> tuple[bytes, bytes]:
        encapsulation_key, decapsulation_key = self._kem.keygen()
        return bytes(encapsulation_key), bytes(decapsulation_key)

    def encapsulate(self, public_key: bytes) -> tuple[bytes, bytes]:
        shared, ciphertext = self._kem.encaps(public_key)  # kyber-py returns (key, ciphertext)
        return bytes(ciphertext), bytes(shared)

    def decapsulate(self, secret_key: bytes, ciphertext: bytes) -> bytes:
        return bytes(self._kem.decaps(secret_key, ciphertext))


_BACKENDS = {"liboqs": LiboqsBackend, "kyber-py": KyberPyBackend}
_cached: KemBackend | None = None


def get_kem() -> KemBackend:
    """The process-wide KEM backend, built once."""
    global _cached
    if _cached is not None:
        return _cached

    requested = os.environ.get("PQC_KEM_BACKEND", "").strip().lower()
    if requested:
        if requested not in _BACKENDS:
            raise ValueError(f"PQC_KEM_BACKEND={requested!r} is not one of {sorted(_BACKENDS)}")
        _cached = _BACKENDS[requested]()
        return _cached

    try:
        _cached = LiboqsBackend()
    except Exception:  # not installed, or no toolchain to build it
        _cached = KyberPyBackend()
    return _cached


def reset_kem_cache() -> None:
    """Only for tests that switch backends."""
    global _cached
    _cached = None
