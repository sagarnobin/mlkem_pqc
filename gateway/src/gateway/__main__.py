"""The gateway process: python -m gateway

Listens for 15 meter sessions, batches their readings every second, and forwards them to
FastAPI over one session it dials itself.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import sys
from pathlib import Path

from pqc_common.crypto import ensure_pki, load_identity
from pqc_common.models import CryptoMode

from gateway.batcher import Batcher
from gateway.config import GatewayConfig
from gateway.meter_server import MeterServer
from gateway.state import GatewayState
from gateway.uplink import Uplink


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m gateway", description="PQC edge gateway")
    parser.add_argument("--listen-host", default="127.0.0.1")
    parser.add_argument("--listen-port", type=int, default=9443)
    parser.add_argument("--cloud-url", default="ws://127.0.0.1:8000/ws/gateway")
    parser.add_argument("--uplink", choices=["secure", "plain"], default="secure",
                        help="secure runs an ML-KEM session inside the WebSocket; plain sends JSON")
    parser.add_argument("--uplink-mode", choices=["classical", "hybrid", "pq_only"], default="pq_only",
                        help="mode for the gateway's own session to FastAPI")
    parser.add_argument("--pki", type=Path, default=Path("pki"))
    parser.add_argument("--uplink-renewal-seconds", type=float, default=3600.0,
                        help="renew the cloud session's keys this often (0 turns it off)")
    parser.add_argument("--buffer-batches", type=int, default=900, help="batches held while the cloud is away")
    parser.add_argument("--min-mode", choices=["classical", "hybrid", "pq_only"], default="classical",
                        help="policy: lowest mode a meter may use")
    parser.add_argument("--no-classical-fallback", action="store_true",
                        help="policy: refuse a classical session from a meter that was protected")
    parser.add_argument("--no-classical-only-meters", action="store_true",
                        help="policy: refuse meters that can only do classical")
    parser.add_argument("--no-cloud", action="store_true", help="run without an uplink, for meter-side testing")
    parser.add_argument("--log-level", default="INFO")
    return parser


async def run(args: argparse.Namespace) -> None:
    config = GatewayConfig(
        listen_host=args.listen_host,
        listen_port=args.listen_port,
        cloud_url=args.cloud_url,
        uplink_mode=args.uplink,
        uplink_target_mode=args.uplink_mode,
        pki_root=args.pki,
        uplink_buffer_batches=args.buffer_batches,
        uplink_renewal_seconds=args.uplink_renewal_seconds,
    )
    ensure_pki(config.pki_root, [config.gateway_id, config.cloud_name])
    identity = load_identity(config.pki_root, config.gateway_id)

    state = GatewayState(config)
    state.policy.min_required_mode = CryptoMode(args.min_mode)
    state.policy.allow_classical_fallback = not args.no_classical_fallback
    state.policy.allow_classical_only_meters = not args.no_classical_only_meters

    uplink = Uplink(config, state, identity)
    server = MeterServer(config, state, identity)
    batcher = Batcher(config, state, uplink)

    tasks = [
        asyncio.create_task(server.run(), name="meter-server"),
        asyncio.create_task(batcher.run(), name="batcher"),
    ]
    if not args.no_cloud:
        tasks.append(asyncio.create_task(uplink.run(), name="uplink"))
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def main() -> int:
    args = build_parser().parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)-18s %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stderr,
    )
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run(args))
    print("gateway stopped", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
