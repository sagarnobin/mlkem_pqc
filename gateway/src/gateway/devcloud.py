"""A stand-in for FastAPI, so the edge and gateway can be run and demonstrated today.

It speaks exactly the contract in docs/gateway-cloud-contract.md: it accepts the gateway's
WebSocket, runs the server half of the handshake when the uplink is secure, prints one line
per batch, and sends commands and policy changes back down the same socket.

Replace it with the real /ws/gateway endpoint; nothing on the gateway side changes.

    python -m gateway.devcloud --port 8000
    python -m gateway.devcloud --out batches.jsonl        # keep every batch for inspection
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import sys
import uuid
from pathlib import Path

import websockets

from pqc_common.crypto import ensure_pki, load_identity
from pqc_common.models import CryptoMode
from pqc_common.protocol import (
    ChannelClosed,
    FrameReader,
    HandshakeFailed,
    ProtocolError,
    SecureSession,
    WebSocketChannel,
    server_handshake,
)
from pqc_common.protocol.messages import BATCH, BATCH_ACK, COMMAND, GATEWAY_HELLO, POLICY

log = logging.getLogger("devcloud")

HELP = """
Stub cloud commands (they travel down to the gateway, and on to a meter)

  cmd <target> <command> [key=value ...]   e.g. cmd METER-003 request_migration to_mode=pq_only
  policy <key> <value>                     e.g. policy min_required_mode hybrid
  last                                     print the most recent batch in full
  quit
""".strip()


class DevCloud:
    def __init__(self, identity, *, secure: bool, out: Path | None) -> None:
        self.identity = identity
        self.secure = secure
        self.out = out
        self.session: SecureSession | None = None
        self.channel: WebSocketChannel | None = None
        self.gateway_id: str | None = None
        self.batches = 0
        self.readings = 0
        self.last_batch: dict | None = None

    async def handle(self, socket) -> None:
        channel = WebSocketChannel(socket, peer="gateway")
        session: SecureSession | None = None
        try:
            if self.secure:
                outcome = await server_handshake(
                    channel,
                    self.identity,
                    choose_mode=lambda offered, preferred, client: (
                        CryptoMode(preferred) if preferred in offered else CryptoMode(offered[-1]),
                        None,
                    ),
                    policy_snapshot={"source": "devcloud"},
                )
                session = outcome.session
                log.info("gateway %s connected in %s mode", outcome.peer_id, outcome.mode_agreed.value)
            self.channel, self.session = channel, session
            await self._serve(channel, session)
        except (ChannelClosed, ProtocolError, HandshakeFailed) as exc:
            log.warning("gateway link ended: %s", exc)
        finally:
            self.channel, self.session = None, None

    async def _serve(self, channel, session: SecureSession | None) -> None:
        frames = FrameReader(channel)
        try:
            while True:
                frame = await frames.next(None)
                if frame is None:
                    continue
                message = session.unpack(frame) if session is not None else frame
                kind = message.get("type")
                if kind == GATEWAY_HELLO:
                    self.gateway_id = message.get("gateway_id")
                    log.info("hello from %s (uplink %s)", self.gateway_id, message.get("uplink_mode"))
                elif kind == BATCH:
                    await self._take_batch(channel, session, message)
                else:
                    log.info("gateway sent a %s", kind)
        finally:
            await frames.aclose()

    async def _take_batch(self, channel, session, batch: dict) -> None:
        self.batches += 1
        self.readings += len(batch.get("readings") or [])
        self.last_batch = batch
        if self.out:
            with self.out.open("a") as handle:
                handle.write(json.dumps(batch) + "\n")

        devices = batch.get("devices") or []
        online = sum(1 for d in devices if d.get("status") == "online")
        modes: dict[str, int] = {}
        for device in devices:
            modes[device["current_mode"]] = modes.get(device["current_mode"], 0) + 1
        delayed = sum(1 for r in batch.get("readings") or [] if r.get("delayed"))
        events = {
            "handshakes": len(batch.get("handshake_events") or []),
            "migrations": len(batch.get("migration_events") or []),
            "fallbacks": len(batch.get("fallback_events") or []),
            "renewals": len(batch.get("key_renewals") or []),
        }
        interesting = {k: v for k, v in events.items() if v}
        print(
            f"batch {batch.get('sequence'):>5}  readings={len(batch.get('readings') or []):>3}"
            f" delayed={delayed:<3} online={online}/{len(devices)}"
            f"  {' '.join(f'{k}={v}' for k, v in sorted(modes.items()))}"
            + (f"  events: {interesting}" if interesting else "")
            + ("  [replayed]" if batch.get("replayed") else ""),
            flush=True,
        )
        for event in batch.get("fallback_events") or []:
            print(f"   ! fallback {event['device_id']} {event['fallback_type']} ({event.get('reason')})", flush=True)
        for event in batch.get("migration_events") or []:
            mark = "ok" if event["success"] else f"failed ({event.get('failure_reason')})"
            print(f"   > migration {event['device_id']} {event['from_mode']}->{event['to_mode']} {mark}", flush=True)
        for event in batch.get("handshake_events") or []:
            if not event["success"]:
                print(f"   ! handshake {event.get('device_id')} failed: {event.get('failure_reason')}", flush=True)

        await self._send(channel, session, {"type": BATCH_ACK, "batch_id": batch.get("batch_id")})

    async def _send(self, channel, session, payload: dict) -> None:
        if session is None:
            await channel.send(payload)
        else:
            await session.send(channel, payload)

    async def send_command(self, target: str, command: str, params: dict) -> bool:
        if self.channel is None:
            return False
        await self._send(self.channel, self.session, {
            "type": COMMAND,
            "command_id": str(uuid.uuid4()),
            "target": target,
            "command": command,
            "params": params,
        })
        return True

    async def send_policy(self, policy: dict) -> bool:
        if self.channel is None:
            return False
        await self._send(self.channel, self.session, {"type": POLICY, "policy": policy, "set_by": "devcloud"})
        return True


def _parse_params(tokens: list[str]) -> dict:
    params: dict = {}
    for token in tokens:
        key, _, value = token.partition("=")
        if value in ("true", "false"):
            params[key] = value == "true"
        elif value.isdigit():
            params[key] = int(value)
        else:
            params[key] = value
    return params


async def read_console(cloud: DevCloud) -> None:
    loop = asyncio.get_running_loop()
    print(HELP, flush=True)
    while True:
        line = await loop.run_in_executor(None, sys.stdin.readline)
        if not line:
            await asyncio.Event().wait()  # input ended; keep serving the gateway
            return
        parts = line.split()
        if not parts:
            continue
        verb = parts[0].lower()
        if verb in ("quit", "exit"):
            return
        if verb == "last":
            print(json.dumps(cloud.last_batch, indent=2)[:4000], flush=True)
            continue
        if verb == "cmd" and len(parts) >= 3:
            ok = await cloud.send_command(parts[1], parts[2], _parse_params(parts[3:]))
            print("  sent" if ok else "  no gateway connected", flush=True)
            continue
        if verb == "policy" and len(parts) >= 3:
            value: object = parts[2]
            if parts[2] in ("true", "false"):
                value = parts[2] == "true"
            ok = await cloud.send_policy({parts[1]: value})
            print("  sent" if ok else "  no gateway connected", flush=True)
            continue
        print(HELP, flush=True)


async def run(args: argparse.Namespace) -> None:
    ensure_pki(args.pki, ["FASTAPI", "GATEWAY"])
    identity = load_identity(args.pki, "FASTAPI")
    cloud = DevCloud(identity, secure=args.uplink == "secure", out=args.out)

    async def handler(socket):
        await cloud.handle(socket)

    async with websockets.serve(handler, args.host, args.port, max_size=16 * 1024 * 1024):
        log.info("stub cloud listening on ws://%s:%d%s", args.host, args.port, args.path)
        console = asyncio.create_task(read_console(cloud), name="console")
        try:
            await console
        finally:
            console.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await console


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m gateway.devcloud", description="Stub FastAPI for the gateway")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--path", default="/ws/gateway", help="shown in the log only; any path is accepted")
    parser.add_argument("--uplink", choices=["secure", "plain"], default="secure")
    parser.add_argument("--pki", type=Path, default=Path("pki"))
    parser.add_argument("--out", type=Path, default=None, help="append every batch to this JSONL file")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)-10s %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stderr,
    )
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run(args))
    print("devcloud stopped", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
