#!/usr/bin/env bash
# Creates .venv and installs the edge, gateway and shared packages.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -d .venv ]; then
  echo "creating .venv"
  python3 -m venv .venv
fi

./.venv/bin/python -m pip install --upgrade pip
./.venv/bin/python -m pip install -e shared -e edge -e gateway
./.venv/bin/python -m pip install pytest

echo
echo "ML-KEM backend in use:"
./.venv/bin/python -c "from pqc_common.crypto import get_kem, ALGORITHM; print(' ', get_kem().name, ALGORITHM)"
echo
echo "Done. Next: ./scripts/run_all.sh"
echo "liboqs is optional. With cmake and a C compiler available:"
echo "  ./.venv/bin/python -m pip install liboqs-python"
