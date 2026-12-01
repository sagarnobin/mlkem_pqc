# ML-KEM PQC

> **Status:** the frontend, backend APIs, and edge and gateway processes are in place.
> The gateway streams batches to FastAPI over an authenticated ML-KEM WebSocket, and the
> dashboard shows that data live: FastAPI pushes each saved batch over `/ws/dashboard`.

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
Create the database schema with `poetry run python scripts/setup_db.py` (from `backend`) before connecting the gateway.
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

The dashboard loads a snapshot from FastAPI's REST API, then FastAPI pushes every saved
batch to it over `WS /ws/dashboard`. If that socket drops, the dashboard polls REST every 2
seconds until it is back. See [docs/dashboard-websocket.md](docs/dashboard-websocket.md) for
the message format and [frontend/README.md](frontend/README.md).

### Running the whole system

Readings come from the 15 simulated meters, so all four parts must be running. Start the
database once, then each part in its own terminal:

```bash
cd backend && poetry run python scripts/setup_db.py                       # once per database
cd backend && poetry run uvicorn app.main:app --port 8000                 # FastAPI
bash scripts/run_all.sh --skip-cloud                                      # gateway + meters
cd frontend && npm run dev                                                # http://localhost:5173
```

`run_all.sh --skip-cloud` points the gateway at the real FastAPI instead of the stub and
leaves the edge control prompt in that terminal; type `help` there.

## Tests

```bash
python -m pytest shared/tests edge/tests gateway/tests    # edge and gateway, 50 tests
cd backend && poetry run pytest                            # backend
```

## END TO END STEP BY STEP DEMO

```bash
poetry run uvicorn app.main:app --port 8000
```
Check that http://127.0.0.1:8000/health

```bash
.venv\Scripts\activate.bat
python -m gateway --listen-port 9443 --cloud-url ws://127.0.0.1:8000/ws/gateway --uplink secure
```

```bash
.venv\Scripts\activate.bat
python -m edge --gateway-port 9443 --meters 15
```


```bash
cd frontend
npm run dev
```

1. Open http://127.0.0.1:8000/devices in the browser. You should see 15 meters with "status":"online"
2. Open http://127.0.0.1:8000/readings/latest. It should show one fresh reading per meter.
3. Check Database
