# Frontend

A React and TypeScript security-monitor dashboard. It shows fleet status, a system map of
the four links and one card per meter, all with live data from the FastAPI backend.

## Setup

Requires Node.js and npm.

```bash
npm install
npm run dev
```

Open http://localhost:5173. The backend allows this origin by default (`CORS_ORIGINS` in
`backend/.env`).

## Live data

The dashboard reads everything from the FastAPI backend's REST API; it never talks to
Supabase, the gateway or the meters directly.

| What | Endpoint |
|---|---|
| Meter identity, status, mode, firmware, buffer, renewal | `GET /devices` |
| Last 60 s of readings, for the value and sparkline | `GET /readings?since=…` |
| Gateway-to-FastAPI uplink mode | `GET /sessions?active=true&participant=FASTAPI` |
| Open fallback alerts | `GET /fallback-events?acknowledged=false` |

It polls these every 2 seconds, because the backend has no dashboard WebSocket yet
(`/ws/dashboard`, SCRUM-40). Polling pauses while the tab is hidden. If the API drops out,
the last known data stays on screen and is marked as stale, and the page reconnects on its
own. When `/ws/dashboard` exists, only `src/hooks/useLiveFleet.ts` needs to change.

The backend's API address defaults to `http://localhost:8000`. To change it, copy
`.env.example` to `.env.local` and set `VITE_API_BASE_URL`.

For real data, the backend, gateway and meters must be running; see the repository README.

## Where things are

| Path | Contents |
|---|---|
| `src/api/` | Response types and the fetch client for the backend |
| `src/hooks/useLiveFleet.ts` | Polling, stale handling, pause while hidden |
| `src/hooks/useBackendHealth.ts` | The `/health` check behind the header status |
| `src/features/fleet/mapFleet.ts` | Rules that turn backend rows into meter cards and fleet totals |
| `src/features/fleet/FleetSummary.tsx` | Fleet status numbers and the migration progress bar |
| `src/features/meters/` | Meter cards and their parts |
| `src/features/system-map/` | The system map |

### Meter status rules

`mapFleet.ts` gives each meter one status, checked in this order:

| Status | When |
|---|---|
| Offline | The device is offline, or has sent no reading for 30 s |
| Migrating | The device reports `migrating` |
| Fallback | The meter has an unacknowledged fallback alert |
| Downgrade | Its current mode is below its target mode |
| Not migrated | It runs classical |
| Protected | Anything else (hybrid or ML-KEM) |

A meter counts as protected end to end only when it is Protected and the gateway uplink is
hybrid or ML-KEM. The suggested action is always the next migration step
(classical → hybrid → ML-KEM), because the backend migrates one step at a time.
