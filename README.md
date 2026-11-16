# ML-KEM PQC

> **Status:** the frontend, backend APIs, and edge and gateway processes are in place.
> The gateway streams batches to FastAPI over an authenticated ML-KEM WebSocket.

## Project structure

```text
.
├── backend/       # FastAPI application, migrations, and tests
├── docs/          # Decisions, specifications, and the gateway-to-cloud contract
├── edge/          # 15 simulated meters, one process
├── frontend/      # React + TypeScript dashboard
├── gateway/       # Session termination, batching, and the cloud uplink
├── scripts/       # Project setup and run scripts
└── shared/        # Shared PQC models, crypto, and protocol code
```

## Clone and get started

```bash
git clone https://github.com/sagarnobin/mlkem_pqc.git
cd mlkem_pqc
```

**Dashboard**

```bash
cd frontend
npm install
npm run dev
```

**Edge and gateway**

```bash
./scripts/setup.sh        # Windows: .\scripts\setup.ps1
./scripts/run_all.sh      # Windows: .\scripts\run_all.ps1
```

That starts a stub cloud, the gateway, and 15 meters. Controls go in the edge terminal;
type `help`. See [docs/edge-gateway.md](docs/edge-gateway.md) for what each process does
and how the cryptography works.

**Backend**

```bash
cd backend
poetry install
poetry run uvicorn app.main:app --reload
```

For detailed Python, database, server, and test setup, see [backend/README.md](backend/README.md).
Apply `backend/migrations/20261115_gateway_ingest_fields.sql` before connecting the gateway.
The backend and gateway must share the repository-root `pki/` directory (created on first run).
The gateway uplink defaults to secure ML-KEM; plaintext uplinks are disabled by default.

## Connecting the dashboard to real data

The gateway produces a batch of readings, device states and events every second and sends
it over one WebSocket it dials. FastAPI's `/ws/gateway` endpoint authenticates the gateway,
upserts batches into Supabase, sends acknowledgements and pushes the saved gateway policy
after each connection. The REST endpoints `/gateway/commands` and `/gateway/policy` provide
the gateway downlink. The existing per-device protocol and simulator control endpoints are
also available under `/devices/{device_id}`.

[docs/gateway-cloud-contract.md](docs/gateway-cloud-contract.md) documents the frames,
persistence order and API endpoints. `python -m gateway.devcloud` remains available as a
local stub for edge/gateway demonstrations.

## Tests

```bash
python -m pytest shared/tests edge/tests gateway/tests    # edge and gateway, 36 tests
cd backend && poetry run pytest                            # backend
```

## END TO END STEP BY STEP DEMO

```bash
poetry run uvicorn app.main:app --port 8000
```
Check that http://127.0.0.1:8000/health

```bash
python -m gateway --listen-port 9443 --cloud-url ws://127.0.0.1:8000/ws/gateway --uplink secure
```

```bash
python -m edge --gateway-port 9443 --meters 15
```
1. Open http://127.0.0.1:8000/devices in the browser. You should see 15 meters with "status":"online"
2. Open http://127.0.0.1:8000/readings/latest. It should show one fresh reading per meter.
3. Check Database
