# Dashboard live feed: `WS /ws/dashboard`

FastAPI pushes gateway data to every open dashboard as soon as a batch is saved. The feed
is one way: the dashboard listens, and every action (migrate, acknowledge, policy) stays
on the REST API. Code: `backend/app/ws/dashboard.py`; client: `frontend/src/hooks/useLiveFleet.ts`.

| | |
|---|---|
| URL | `ws://<api host>/ws/dashboard`, e.g. `ws://localhost:8000/ws/dashboard` |
| Authentication | none, like the REST read endpoints |
| Protocol version | 1, sent in `welcome` |
| Encoding | one JSON text frame per message |

## Message format

Every message has the same three fields:

```json
{"type": "telemetry", "timestamp": "2026-11-16T19:44:52.994487Z", "payload": { … }}
```

- `type`: one of the types below. Clients ignore types they do not know.
- `timestamp`: when FastAPI sent it, UTC ISO 8601. Event times are inside `payload`.
- `payload`: always an object.

## Server to dashboard

| Type | When | Payload |
|---|---|---|
| `welcome` | once, right after connecting | `protocol_version`, `gateway: {connected, uplink_mode}` |
| `gateway_status` | the gateway connects or disconnects | `connected`, `uplink_mode` (`classical`, `hybrid`, `pq_only`, `plain`, or `null`) |
| `telemetry` | every saved batch, about once a second | `batch_id`, `sequence`, `sent_at`, `replayed`, `gateway_buffer_held`, `rejected_readings`, `readings[]`, `devices[]` (the whole fleet) |
| `session_changed` | a session opened or closed | a session row: `session_id`, `participant_a`, `participant_b`, `mode`, `started_at`, `ended_at`, `end_reason` |
| `handshake_result` | a handshake attempt | a handshake event row |
| `migration_completed` | a migration attempt, successful or not | a migration event row, with `success` |
| `fallback_occurred` | a fallback; the dashboard raises an alert | a fallback event row, with `reason` |
| `key_renewal_done` | a key renewal | a key renewal row |
| `pong` | answer to a client `ping` | `{}` |
| `error` | the client sent something the feed does not accept | `code` (`invalid_json`, `unsupported_message`), `detail` |

The rows have the same fields as in a gateway batch, see
[gateway-cloud-contract.md](gateway-cloud-contract.md). A batch becomes one `telemetry`
message followed by its events, in the order of the table. Nothing is sent for a batch
that failed to save, so the feed never shows data the REST API cannot return.

## Dashboard to server

Only `{"type": "ping"}`, answered with `pong`. The dashboard pings every 5 seconds,
because the feed is silent while the gateway is away and silence must not look like a
dead socket. Anything else gets an `error` message; the socket stays open and other
dashboards are not affected.

## Connections

- **Many dashboards.** Each one gets its own queue (256 messages) and sender, so a slow or
  dead browser never delays gateway ingest or the other dashboards.
- **Too slow.** A dashboard whose queue fills up is closed with code `1013` (try again
  later). It reconnects and reloads over REST.
- **Disconnects.** A clean close and a vanished browser (the next send fails) both remove
  only that dashboard and are logged. Broadcast errors are logged and never reach ingest.
- **Reconnecting.** A new connection gets a fresh `welcome`. The feed does not replay what
  was missed: the dashboard reloads a full snapshot over REST every time it connects.

## How the dashboard uses it

1. Load a snapshot over REST: devices, the last 60 s of readings, the uplink session, open
   fallbacks.
2. Open the feed and apply each message to that snapshot: `telemetry` replaces devices and
   appends readings, `fallback_occurred` adds an alert, `session_changed` and
   `gateway_status` update the uplink. A disconnected gateway shows "No link" at once,
   even if its uplink row was never closed.
3. Re-read everything over REST every 30 s, and when a gateway connects, to pick up
   changes made outside the feed (such as an acknowledged alert).
4. If the socket drops: poll REST every 2 s and reconnect with backoff (1 s up to 15 s).
   The caption says `LIVE · PUSHED` or `LIVE · POLLING`.
