#!/usr/bin/env bash
# Starts the stub cloud and the gateway in the background, then the edge in the
# foreground so you can type controls at it. Ctrl-C stops all three.
#
#   ./scripts/run_all.sh                 stub cloud on 8000
#   ./scripts/run_all.sh --skip-cloud    when the real FastAPI is already running
set -euo pipefail
cd "$(dirname "$0")/.."

CLOUD_PORT=8000
GATEWAY_PORT=9443
METERS=15
UPLINK=secure
SKIP_CLOUD=0
while [ $# -gt 0 ]; do
  case "$1" in
    --cloud-port) CLOUD_PORT="$2"; shift 2;;
    --gateway-port) GATEWAY_PORT="$2"; shift 2;;
    --meters) METERS="$2"; shift 2;;
    --uplink) UPLINK="$2"; shift 2;;
    --skip-cloud) SKIP_CLOUD=1; shift;;
    *) echo "unknown option: $1" >&2; exit 2;;
  esac
done

PY=./.venv/bin/python
[ -x "$PY" ] || { echo "no .venv yet. Run ./scripts/setup.sh first" >&2; exit 1; }

mkdir -p logs
pids=()
cleanup() { for pid in "${pids[@]:-}"; do kill "$pid" 2>/dev/null || true; done; }
trap cleanup EXIT INT TERM

if [ "$SKIP_CLOUD" -eq 0 ]; then
  echo "stub cloud  -> logs/devcloud.log  (batch summaries)"
  $PY -m gateway.devcloud --port "$CLOUD_PORT" --uplink "$UPLINK" > logs/devcloud.log 2>&1 &
  pids+=($!)
  sleep 2
fi

echo "gateway     -> logs/gateway.log"
$PY -m gateway --listen-port "$GATEWAY_PORT" \
  --cloud-url "ws://127.0.0.1:$CLOUD_PORT/ws/gateway" --uplink "$UPLINK" > logs/gateway.log 2>&1 &
pids+=($!)
sleep 2

echo "edge        -> this terminal. Type help. Ctrl-C or quit to stop everything."
echo
$PY -m edge --gateway-port "$GATEWAY_PORT" --meters "$METERS" 2> logs/edge.log
