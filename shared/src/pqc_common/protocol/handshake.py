"""The handshake, exactly the seven steps in the spec.

    1. the client connects and offers its modes and firmware version
    2. the server checks its policy and picks a mode
    3. the client sends fresh temporary public keys (ML-KEM, plus X25519 in hybrid)
    4. the server returns the ciphertext and signs the handshake so far
    5. the client verifies that signature, opens the secret and signs its own side
    6. both derive the session keys and confirm they match; temporary keys are discarded
    7. the result is recorded as an event: modes offered, mode agreed, success, reason

The signature in step 4 covers the running transcript, and the transcript starts with the
client's list of offered modes. An attacker who edits that list to force classical breaks
the signature, which is the defence against a downgrade attack.

The same code serves both links: meter to gateway, and gateway to FastAPI.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import uuid
from dataclasses import dataclass, field
from typing import Callable

from pqc_common.crypto.identity import Identity, IdentityError, verify_signature
from pqc_common.crypto.kem import get_kem
from pqc_common.crypto.keyschedule import derive_session_keys, x25519_exchange, x25519_keypair
from pqc_common.models.enums import CryptoMode, uses_kem, uses_x25519
from pqc_common.protocol.frames import Channel, ChannelClosed, ProtocolError, canon
from pqc_common.protocol.messages import (
    CLIENT_FINISH,
    CLIENT_HELLO,
    CONFIRM,
    HANDSHAKE_ABORT,
    HANDSHAKE_REJECT,
    KEY_CONFIRM,
    KEY_SHARE,
    PROTOCOL_VERSION,
    REKEY_CONFIRM,
    REKEY_INIT,
    SERVER_HELLO,
    Reason,
)
from pqc_common.protocol.session import SecureSession

NONCE_BYTES = 16
DEFAULT_TIMEOUT = 10.0


class HandshakeFailed(Exception):
    """A handshake did not complete. Carries what the event log needs."""

    def __init__(
        self,
        reason: str,
        *,
        peer_id: str = "",
        modes_offered: list[str] | None = None,
        mode_agreed: CryptoMode | None = None,
        session_id: str = "",
        detail: str = "",
        peer_firmware: str | None = None,
    ) -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.peer_id = peer_id
        self.modes_offered = modes_offered or []
        self.mode_agreed = mode_agreed
        self.session_id = session_id
        self.detail = detail
        self.peer_firmware = peer_firmware


@dataclass
class HandshakeOutcome:
    session: SecureSession
    session_id: str
    mode_agreed: CryptoMode
    modes_offered: list[str]
    peer_id: str
    peer_firmware: str | None = None
    policy: dict = field(default_factory=dict)


class _Transcript:
    """A running SHA-256 over the handshake messages, with the signature field excluded."""

    def __init__(self) -> None:
        self._hash = hashlib.sha256()

    def add(self, message: dict) -> None:
        body = {k: v for k, v in message.items() if k != "sig"}
        self._hash.update(canon(body))

    def digest(self) -> bytes:
        return self._hash.copy().digest()


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def _unb64(value: str, label: str) -> bytes:
    try:
        return base64.b64decode(value, validate=True)
    except Exception as exc:
        raise ProtocolError(f"{label} is not base64") from exc


async def _expect(channel: Channel, timeout: float) -> dict:
    try:
        return await asyncio.wait_for(channel.recv(), timeout)
    except asyncio.TimeoutError as exc:
        raise HandshakeFailed(Reason.TIMEOUT, detail="peer did not answer in time") from exc
    except ChannelClosed as exc:
        raise HandshakeFailed(Reason.LINK_DOWN, detail=str(exc)) from exc


def _key_share(mode: CryptoMode) -> tuple[dict, dict]:
    """Fresh temporary keys for one handshake. Returns (wire fields, private material)."""
    wire: dict = {}
    secret: dict = {}
    if uses_kem(mode):
        public_key, secret_key = get_kem().generate_keypair()
        wire["kem_public_key"] = _b64(public_key)
        secret["kem_secret_key"] = secret_key
    if uses_x25519(mode):
        private, public = x25519_keypair()
        wire["x25519_public_key"] = _b64(public)
        secret["x25519_private"] = private
    return wire, secret


def _client_secrets(mode: CryptoMode, secret: dict, answer: dict) -> list[bytes]:
    """Open the server's answer. Order of the returned secrets is part of the key schedule."""
    secrets: list[bytes] = []
    if uses_x25519(mode):
        peer = _unb64(answer.get("x25519_public_key", ""), "x25519 public key")
        secrets.append(x25519_exchange(secret["x25519_private"], peer))
    if uses_kem(mode):
        ciphertext = _unb64(answer.get("kem_ciphertext", ""), "ML-KEM ciphertext")
        try:
            secrets.append(get_kem().decapsulate(secret["kem_secret_key"], ciphertext))
        except Exception as exc:
            raise HandshakeFailed(Reason.KEM_DECAPSULATION_FAILED, detail=str(exc)) from exc
    return secrets


def _server_secrets(mode: CryptoMode, share: dict) -> tuple[list[bytes], dict]:
    secrets: list[bytes] = []
    answer: dict = {}
    if uses_x25519(mode):
        peer = _unb64(share.get("x25519_public_key", ""), "x25519 public key")
        private, public = x25519_keypair()
        secrets.append(x25519_exchange(private, peer))
        answer["x25519_public_key"] = _b64(public)
    if uses_kem(mode):
        public_key = _unb64(share.get("kem_public_key", ""), "ML-KEM public key")
        try:
            ciphertext, shared = get_kem().encapsulate(public_key)
        except Exception as exc:
            raise HandshakeFailed(Reason.MLKEM_HANDSHAKE_FAILED, detail=str(exc)) from exc
        secrets.append(shared)
        answer["kem_ciphertext"] = _b64(ciphertext)
    return secrets, answer


async def client_handshake(
    channel: Channel,
    identity: Identity,
    *,
    client_id: str,
    firmware_version: str,
    target_mode: CryptoMode,
    modes_offered: list[str],
    server_name: str,
    fail_kem_reason: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> HandshakeOutcome:
    """Run the client half. The meter always starts the handshake; so does the gateway toward FastAPI.

    `fail_kem_reason` is the Simulate ML-KEM failure control: the client abandons the
    handshake at step 3 with that reason, which is what triggers the fallback path.
    """
    target_mode = CryptoMode(target_mode)
    transcript = _Transcript()

    nonce_client = os.urandom(NONCE_BYTES)
    hello = {
        "type": CLIENT_HELLO,
        "protocol_version": PROTOCOL_VERSION,
        "client_id": client_id,
        "firmware_version": firmware_version,
        "modes_offered": list(modes_offered),
        "preferred_mode": target_mode.value,
        "nonce": _b64(nonce_client),
        "certificate": identity.certificate_pem,
    }
    transcript.add(hello)
    await channel.send(hello)

    server_hello = await _expect(channel, timeout)
    if server_hello.get("type") == HANDSHAKE_REJECT:
        raise HandshakeFailed(
            server_hello.get("reason", Reason.PEER_REJECTED),
            peer_id=server_name,
            modes_offered=list(modes_offered),
            detail=server_hello.get("detail", ""),
        )
    if server_hello.get("type") != SERVER_HELLO:
        raise HandshakeFailed(Reason.PROTOCOL_ERROR, detail=f"expected {SERVER_HELLO}, got {server_hello.get('type')}")

    session_id = str(server_hello.get("session_id", ""))
    agreed_label = server_hello.get("mode_agreed", "")
    if agreed_label not in modes_offered:
        # The server picked something we never offered. Either a bug or tampering.
        raise HandshakeFailed(
            Reason.DOWNGRADE_DETECTED,
            peer_id=server_name,
            modes_offered=list(modes_offered),
            session_id=session_id,
            detail=f"server chose {agreed_label!r}",
        )
    mode = CryptoMode(agreed_label)
    try:
        server_cert = identity.verify_peer(server_hello.get("certificate", ""), server_name)
    except IdentityError as exc:
        raise HandshakeFailed(
            Reason.CERTIFICATE_INVALID, peer_id=server_name, modes_offered=list(modes_offered), detail=str(exc)
        ) from exc
    nonce_server = _unb64(server_hello.get("nonce", ""), "server nonce")
    transcript.add(server_hello)

    if fail_kem_reason and uses_kem(mode):
        # Simulated ML-KEM failure: stop here, and tell the server why so it logs the same reason.
        await channel.send({"type": HANDSHAKE_ABORT, "reason": fail_kem_reason})
        raise HandshakeFailed(
            fail_kem_reason, peer_id=server_name, modes_offered=list(modes_offered), mode_agreed=mode,
            session_id=session_id, detail="simulated by operator control",
        )

    wire, secret = _key_share(mode)
    key_share = {"type": KEY_SHARE, **wire}
    transcript.add(key_share)
    await channel.send(key_share)

    key_confirm = await _expect(channel, timeout)
    if key_confirm.get("type") == HANDSHAKE_REJECT:
        raise HandshakeFailed(
            key_confirm.get("reason", Reason.PEER_REJECTED), peer_id=server_name,
            modes_offered=list(modes_offered), mode_agreed=mode, session_id=session_id,
        )
    if key_confirm.get("type") != KEY_CONFIRM:
        raise HandshakeFailed(Reason.PROTOCOL_ERROR, detail=f"expected {KEY_CONFIRM}, got {key_confirm.get('type')}")
    transcript.add(key_confirm)
    try:
        verify_signature(server_cert, _unb64(key_confirm.get("sig", ""), "server signature"), transcript.digest())
    except IdentityError as exc:
        raise HandshakeFailed(
            Reason.SIGNATURE_INVALID, peer_id=server_name, modes_offered=list(modes_offered),
            mode_agreed=mode, session_id=session_id, detail=str(exc),
        ) from exc

    secrets = _client_secrets(mode, secret, key_confirm)
    keys = derive_session_keys(
        secrets, nonce_client=nonce_client, nonce_server=nonce_server, mode=mode.value, session_id=session_id
    )

    finish = {"type": CLIENT_FINISH}
    transcript.add(finish)
    final = transcript.digest()
    await channel.send({**finish, "sig": _b64(identity.sign(final))})

    session = SecureSession(
        session_id=session_id, mode=mode, keys=keys, role="client",
        local_id=client_id, peer_id=server_name, transcript=final,
    )
    # Step 6: both sides prove they derived the same keys before any reading moves.
    server_confirm = session.unpack(await _expect(channel, timeout))
    if server_confirm.get("type") != CONFIRM or _unb64(server_confirm.get("transcript", ""), "transcript") != final:
        raise HandshakeFailed(
            Reason.TRANSCRIPT_MISMATCH, peer_id=server_name, modes_offered=list(modes_offered),
            mode_agreed=mode, session_id=session_id,
        )
    await session.send(channel, {"type": CONFIRM, "transcript": _b64(final)})

    return HandshakeOutcome(
        session=session,
        session_id=session_id,
        mode_agreed=mode,
        modes_offered=list(modes_offered),
        peer_id=server_name,
        policy=server_hello.get("policy", {}) or {},
    )


# A policy check returns the mode to use, or None plus a reason code to refuse.
ModeChooser = Callable[[list[str], str, str], tuple[CryptoMode | None, str | None]]


async def server_handshake(
    channel: Channel,
    identity: Identity,
    *,
    choose_mode: ModeChooser,
    policy_snapshot: dict | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> HandshakeOutcome:
    """Run the server half: the gateway toward a meter, or FastAPI toward the gateway."""
    transcript = _Transcript()

    hello = await _expect(channel, timeout)
    if hello.get("type") != CLIENT_HELLO:
        raise HandshakeFailed(Reason.PROTOCOL_ERROR, detail=f"expected {CLIENT_HELLO}, got {hello.get('type')}")
    if hello.get("protocol_version") != PROTOCOL_VERSION:
        raise HandshakeFailed(Reason.PROTOCOL_ERROR, detail=f"protocol version {hello.get('protocol_version')}")

    client_id = str(hello.get("client_id", ""))
    firmware = hello.get("firmware_version")
    modes_offered = [str(m) for m in hello.get("modes_offered", [])]
    preferred = str(hello.get("preferred_mode", ""))
    if not client_id or not modes_offered:
        raise HandshakeFailed(Reason.PROTOCOL_ERROR, detail="client hello is missing an id or its modes")
    transcript.add(hello)

    try:
        client_cert = identity.verify_peer(hello.get("certificate", ""), client_id)
    except IdentityError as exc:
        await channel.send({"type": HANDSHAKE_REJECT, "reason": Reason.CERTIFICATE_INVALID, "detail": str(exc)})
        raise HandshakeFailed(
            Reason.CERTIFICATE_INVALID, peer_id=client_id, modes_offered=modes_offered,
            detail=str(exc), peer_firmware=firmware,
        ) from exc

    mode, refusal = choose_mode(modes_offered, preferred, client_id)
    if mode is None:
        reason = refusal or Reason.NO_SHARED_MODE
        await channel.send({"type": HANDSHAKE_REJECT, "reason": reason})
        raise HandshakeFailed(reason, peer_id=client_id, modes_offered=modes_offered, peer_firmware=firmware)

    session_id = str(uuid.uuid4())
    nonce_server = os.urandom(NONCE_BYTES)
    nonce_client = _unb64(hello.get("nonce", ""), "client nonce")
    server_hello = {
        "type": SERVER_HELLO,
        "protocol_version": PROTOCOL_VERSION,
        "server_id": identity.name,
        "session_id": session_id,
        "mode_agreed": mode.value,
        "nonce": _b64(nonce_server),
        "certificate": identity.certificate_pem,
        "policy": policy_snapshot or {},
    }
    transcript.add(server_hello)
    await channel.send(server_hello)

    share = await _expect(channel, timeout)
    if share.get("type") == HANDSHAKE_ABORT:
        raise HandshakeFailed(
            str(share.get("reason", Reason.MLKEM_HANDSHAKE_FAILED)),
            peer_id=client_id, modes_offered=modes_offered, mode_agreed=mode, session_id=session_id,
            detail="client abandoned the handshake", peer_firmware=firmware,
        )
    if share.get("type") != KEY_SHARE:
        raise HandshakeFailed(
            Reason.PROTOCOL_ERROR, peer_id=client_id, modes_offered=modes_offered, mode_agreed=mode,
            session_id=session_id, detail=f"expected {KEY_SHARE}, got {share.get('type')}",
        )
    transcript.add(share)

    try:
        secrets, answer = _server_secrets(mode, share)
    except HandshakeFailed as failure:
        await channel.send({"type": HANDSHAKE_REJECT, "reason": failure.reason})
        failure.peer_id, failure.modes_offered = client_id, modes_offered
        failure.mode_agreed, failure.session_id = mode, session_id
        raise

    key_confirm = {"type": KEY_CONFIRM, **answer}
    transcript.add(key_confirm)
    await channel.send({**key_confirm, "sig": _b64(identity.sign(transcript.digest()))})

    keys = derive_session_keys(
        secrets, nonce_client=nonce_client, nonce_server=nonce_server, mode=mode.value, session_id=session_id
    )

    finish = await _expect(channel, timeout)
    if finish.get("type") != CLIENT_FINISH:
        raise HandshakeFailed(
            Reason.PROTOCOL_ERROR, peer_id=client_id, modes_offered=modes_offered, mode_agreed=mode,
            session_id=session_id, detail=f"expected {CLIENT_FINISH}, got {finish.get('type')}",
        )
    transcript.add(finish)
    final = transcript.digest()
    try:
        verify_signature(client_cert, _unb64(finish.get("sig", ""), "client signature"), final)
    except IdentityError as exc:
        raise HandshakeFailed(
            Reason.SIGNATURE_INVALID, peer_id=client_id, modes_offered=modes_offered, mode_agreed=mode,
            session_id=session_id, detail=str(exc), peer_firmware=firmware,
        ) from exc

    session = SecureSession(
        session_id=session_id, mode=mode, keys=keys, role="server",
        local_id=identity.name, peer_id=client_id, transcript=final,
    )
    await session.send(channel, {"type": CONFIRM, "transcript": _b64(final)})
    client_confirm = session.unpack(await _expect(channel, timeout))
    if client_confirm.get("type") != CONFIRM or _unb64(client_confirm.get("transcript", ""), "transcript") != final:
        raise HandshakeFailed(
            Reason.TRANSCRIPT_MISMATCH, peer_id=client_id, modes_offered=modes_offered, mode_agreed=mode,
            session_id=session_id, peer_firmware=firmware,
        )

    return HandshakeOutcome(
        session=session,
        session_id=session_id,
        mode_agreed=mode,
        modes_offered=modes_offered,
        peer_id=client_id,
        peer_firmware=firmware,
        policy=policy_snapshot or {},
    )


# --------------------------------------------------------------------------------------
# Key renewal: a fresh key exchange on the same connection, every hour.
# The two messages travel as encrypted records, so the current session authenticates them.
# The client half is split in two, because a live link reads its frames in one loop and
# cannot have a second reader on the same socket.
# --------------------------------------------------------------------------------------


@dataclass
class RekeyPending:
    nonce_client: bytes
    secret: dict


def start_rekey(session: SecureSession) -> tuple[dict, RekeyPending]:
    """Build the REKEY_INIT payload and the state needed to finish."""
    nonce_client = os.urandom(NONCE_BYTES)
    wire, secret = _key_share(session.mode)
    payload = {"type": REKEY_INIT, "nonce": _b64(nonce_client), **wire}
    return payload, RekeyPending(nonce_client=nonce_client, secret=secret)


def finish_rekey(session: SecureSession, pending: RekeyPending, answer: dict) -> None:
    """Install the renewed keys once the server's REKEY_CONFIRM arrives."""
    if answer.get("type") != REKEY_CONFIRM:
        raise ProtocolError(f"expected {REKEY_CONFIRM}, got {answer.get('type')}")
    secrets = _client_secrets(session.mode, pending.secret, answer)
    keys = derive_session_keys(
        secrets,
        nonce_client=pending.nonce_client,
        nonce_server=_unb64(answer.get("nonce", ""), "server nonce"),
        mode=session.mode.value,
        session_id=session.session_id,
    )
    session.install_new_keys(keys)


async def client_rekey(channel: Channel, session: SecureSession, *, timeout: float = DEFAULT_TIMEOUT) -> None:
    """Renew in one call. Only safe when nothing else is reading the channel."""
    payload, pending = start_rekey(session)
    await session.send(channel, payload)
    finish_rekey(session, pending, session.unpack(await _expect(channel, timeout)))


async def server_rekey(channel: Channel, session: SecureSession, request: dict) -> None:
    """Answer a REKEY_INIT and switch to the renewed keys.

    The CONFIRM leaves under the old keys and the new ones are installed straight after,
    under the session's send lock, so a record sent by another task cannot land in between.
    """
    secrets, answer = _server_secrets(session.mode, request)
    nonce_server = os.urandom(NONCE_BYTES)
    keys = derive_session_keys(
        secrets,
        nonce_client=_unb64(request.get("nonce", ""), "client nonce"),
        nonce_server=nonce_server,
        mode=session.mode.value,
        session_id=session.session_id,
    )
    await session.send_then_install(
        channel, {"type": REKEY_CONFIRM, "nonce": _b64(nonce_server), **answer}, keys
    )
