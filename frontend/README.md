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

The dashboard reads everything from the FastAPI backend; it never talks to Supabase, the
gateway or the meters directly. It loads a snapshot over REST, then listens for changes on
the live feed, `WS /ws/dashboard`.

| What | Endpoint |
|---|---|
| Meter identity, status, mode, firmware, buffer, renewal | `GET /devices` |
| Last 60 s of readings, for the value and sparkline | `GET /readings?since=…` |
| Gateway-to-FastAPI uplink mode | `GET /sessions?active=true&participant=FASTAPI` |
| Open fallback alerts | `GET /fallback-events?acknowledged=false` |

After that first load, FastAPI pushes each saved gateway batch (readings, the fleet, new
sessions and fallbacks) over the WebSocket, about once a second. The dashboard also re-reads
the REST endpoints every 30 seconds, to pick up changes made elsewhere.

The **System activity** panel lists what happened, newest first: meters going offline and
coming back, the gateway uplink dropping and recovering, the gateway replaying batches it
buffered while the API was away, meters catching up on readings they buffered, migrations
and fallbacks. "Right now" sums up what is still wrong. On load it fills from the REST
history (`/sessions?participant=FASTAPI`, `/migration-events`, `/fallback-events`); after
that, events are worked out from each update, pushed or polled.

If the WebSocket drops, the dashboard polls the REST endpoints every 2 seconds and
reconnects on its own; the caption shows `LIVE · PUSHED` or `LIVE · POLLING`. If the API
drops out too, the last known data stays on screen, marked as stale. The message format is
in [docs/dashboard-websocket.md](../docs/dashboard-websocket.md).

The backend's API address defaults to `http://localhost:8000`. To change it, copy
`.env.example` to `.env.local` and set `VITE_API_BASE_URL`.

For real data, the backend, gateway and meters must be running; see the repository README.

## Where things are

| Path | Contents |
|---|---|
| `src/api/` | Response types and the fetch client for the backend |
| `src/api/liveFeed.ts` | Live feed message types and how each one updates the fleet |
| `src/hooks/useLiveFleet.ts` | REST snapshot, live feed, reconnect, polling fallback, stale handling |
| `src/hooks/useBackendHealth.ts` | The `/health` check behind the header status |
| `src/features/fleet/mapFleet.ts` | Rules that turn backend rows into meter cards and fleet totals |
| `src/features/activity/` | The System activity timeline: outages, recoveries, buffering, migrations, fallbacks |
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
