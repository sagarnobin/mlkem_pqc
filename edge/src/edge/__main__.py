"""The edge process: python -m edge

One terminal, 15 meters, each individually controllable. Type help for the controls, or
drive them from the dashboard once FastAPI is relaying commands through the gateway.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import sys
from pathlib import Path

from edge.config import EdgeConfig
from edge.controls import HELP, parse_cli
from edge.fleet import Fleet


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m edge", description="Simulated ML-KEM meter fleet")
    parser.add_argument("--gateway-host", default="127.0.0.1")
    parser.add_argument("--gateway-port", type=int, default=9443)
    parser.add_argument("--meters", type=int, default=15, help="fleet size (default 15)")
    parser.add_argument("--firmware", default="1.4.2")
    parser.add_argument("--pki", type=Path, default=Path("pki"), help="certificate directory")
    parser.add_argument("--buffer", type=int, default=3600, help="buffered readings per meter")
    parser.add_argument("--renewal-seconds", type=float, default=3600.0)
    parser.add_argument("--seed", type=int, default=None, help="fix the random readings")
    parser.add_argument("--start-mode", default="classical", choices=["classical", "hybrid", "pq_only"],
                        help="mode every meter asks for at startup (the spec starts classical)")
    parser.add_argument("--no-cli", action="store_true", help="do not read controls from stdin")
    parser.add_argument("--log-level", default="INFO")
    return parser


def configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)-22s %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stderr,  # stdout stays readable for the control prompt
    )


async def read_controls(fleet: Fleet) -> None:
    """The local control surface. Works interactively and with a piped script.

    Returns when the operator types quit. On end of input it keeps waiting instead, so a
    piped list of commands does not take the fleet down with it.
    """
    loop = asyncio.get_running_loop()
    device_ids = list(fleet.meters)
    print(HELP, flush=True)
    while True:
        line = await loop.run_in_executor(None, sys.stdin.readline)
        if not line:
            await asyncio.Event().wait()  # input ended; the fleet keeps running
            return
        try:
            parsed = parse_cli(line, device_ids)
        except ValueError as exc:
            print(f"! {exc}", flush=True)
            continue
        if parsed is None:
            continue
        targets, command, params = parsed
        if command in ("quit", "exit"):
            return
        if command == "help":
            print(HELP, flush=True)
            continue
        if command in ("list", "status"):
            print(fleet.table(), flush=True)
            continue
        for device_id in targets:
            result = await fleet.apply_command(device_id, command, params, source="terminal")
            print(("  ok  " if result["ok"] else "  !!  ") + result["detail"], flush=True)


async def run(args: argparse.Namespace) -> None:
    config = EdgeConfig(
        gateway_host=args.gateway_host,
        gateway_port=args.gateway_port,
        fleet_size=args.meters,
        firmware_version=args.firmware,
        pki_root=args.pki,
        buffer_capacity=args.buffer,
        renewal_seconds=args.renewal_seconds,
        seed=args.seed,
    )
    fleet = Fleet(config)
    if args.start_mode != "classical":
        for meter in fleet.meters.values():
            meter.target_mode = type(meter.target_mode)(args.start_mode)

    tasks = [asyncio.create_task(fleet.run(), name="fleet")]
    if not args.no_cli:
        tasks.append(asyncio.create_task(read_controls(fleet), name="controls"))
    try:
        # Whichever finishes first ends the process: the operator quit, or the fleet died.
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            task.result()  # surface a real failure instead of exiting quietly
    finally:
        await fleet.shutdown()


def main() -> int:
    args = build_parser().parse_args()
    configure_logging(args.log_level)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run(args))
    print("edge stopped", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
