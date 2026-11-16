# Gateway to FastAPI contract

What the gateway sends, what it expects back, and what the cloud has to do with it. Both
the gateway uplink and the FastAPI receiver live in this repository.

`backend/app/ws/gateway.py` implements the receiver. `python -m gateway.devcloud` remains
available as a local stand-in.

## The connection

The gateway dials FastAPI and keeps the socket open. It is never called from outside,
because a real gateway sits behind a firewall. Commands come back down the same socket.

| | |
|---|---|
| Transport | WebSocket, default `ws://127.0.0.1:8000/ws/gateway` |
| Who dials | the gateway, with retry and backoff from 2s to 20s |
| Frames | one JSON object per frame, each with a `type` field |
| Direction up | `gateway_hello`, then one `batch` per second |
| Direction down | `command`, `policy`, `batch_ack` (optional) |
| Authentication | ML-KEM secure uplink by default; gateway certificate identity must be `GATEWAY` |

The backend requires a shared `pki/` directory with the gateway. Set
`PQC_PKI_ROOT` to a different shared directory if needed. `PQC_GATEWAY_MIN_MODE` defaults
to `pq_only`; the backend rejects uplink handshakes below that mode. Plain JSON is only
accepted when `PQC_ALLOW_PLAIN_GATEWAY_UPLINK=true` is explicitly configured.

### Two uplink modes

`--uplink plain` sends the JSON above directly. Use it to get the endpoint working.

`--uplink secure` (the default) runs the same ML-KEM handshake inside the WebSocket that
the meters run toward the gateway, and every frame after it is an encrypted record. This
is what makes the gateway-to-FastAPI link protected against harvest now, decrypt later,
so the demo should end up here. The cloud side is six lines:

```python
from pqc_common.crypto import ensure_pki, load_identity
from pqc_common.models import CryptoMode
from pqc_common.protocol import WebSocketChannel, server_handshake

ensure_pki("pki", ["FASTAPI", "GATEWAY"])            # once, at startup
identity = load_identity("pki", "FASTAPI")

channel = WebSocketChannel(websocket, peer="gateway")
outcome = await server_handshake(                     # the gateway starts it
    channel, identity,
    choose_mode=lambda offered, preferred, client: (CryptoMode(preferred), None),
)
batch = await outcome.session.recv(channel)           # decrypted dict
await outcome.session.send(channel, {"type": "command", ...})
```

`outcome.peer_id` is the authenticated gateway name, checked against its certificate. Any
frame that fails to decrypt, or arrives with the wrong record counter, raises, and the
gateway reconnects.

## The batch

One per second, carrying every meter's readings for that second plus the full device
table and whatever events happened. A real one, trimmed to two meters:

```json
{
  "type": "batch",
  "protocol_version": 1,
  "batch_id": "c06d155a-da49-4d61-8985-9072ba415574",
  "sequence": 11,
  "gateway_id": "GATEWAY",
  "sent_at": "2026-11-15T02:52:23.051096Z",
  "replayed": false,
  "gateway_buffer_held": 0,
  "rejected_readings": 0,
  "readings": [
    {"sensor_id": "METER-001", "timestamp": "2026-11-15T02:52:22Z", "value": 249.8, "delayed": false},
    {"sensor_id": "METER-002", "timestamp": "2026-11-15T02:52:22Z", "value": 200.9, "delayed": false}
  ],
  "devices": [
    {"device_id": "METER-001", "display_name": "A", "firmware_version": "1.4.2",
     "status": "online", "current_mode": "hybrid", "target_mode": "hybrid",
     "ml_kem_capable": true, "buffer_held": 0,
     "next_renewal_at": "2026-11-15T03:52:22.981177Z",
     "session_id": "f66f759d-8b10-4fb8-8112-98e0d6329808",
     "last_reading_at": "2026-11-15T02:52:22Z"}
  ],
  "sessions": [
    {"session_id": "f66f759d-8b10-4fb8-8112-98e0d6329808", "participant_a": "METER-001",
     "participant_b": "GATEWAY", "mode": "hybrid",
     "started_at": "2026-11-15T02:52:22.929373Z", "ended_at": null, "end_reason": null}
  ],
  "handshake_events": [
    {"event_id": "f1b67f27-20ab-4cb3-a4b0-daba17e3b15a",
     "session_id": "f66f759d-8b10-4fb8-8112-98e0d6329808", "device_id": "METER-001",
     "modes_offered": ["classical", "hybrid"], "mode_agreed": "hybrid",
     "success": true, "failure_reason": null,
     "occurred_at": "2026-11-15T02:52:22.981156Z"}
  ],
  "migration_events": [
    {"event_id": "fa7dc486-97bc-412e-ab65-68623604dfaf", "device_id": "METER-001",
     "from_mode": "classical", "to_mode": "hybrid", "resulting_mode": "hybrid", "success": true,
     "failure_reason": null, "occurred_at": "2026-11-15T02:52:22.981791Z"}
  ],
  "fallback_events": [],
  "key_renewals": []
}
```

A `fallback_events` entry looks like this, and `reason` is the field that tells an expected
fallback from a suspicious one:

```json
{"event_id": "…", "device_id": "METER-004", "session_id": "…",
 "fallback_type": "simulated", "reason": "simulated_mlkem_failure",
 "occurred_at": "…", "alert_acknowledged": false}
```

`key_renewals` entries are `{"renewal_id", "session_id", "renewed_at", "triggered_by"}`.

Field names and enum labels are already the Supabase column names and enum labels, so
nothing needs renaming on the way in.

## Writing a batch

Insert in this order, or the foreign keys will refuse the events:

1. `devices` — upsert on `device_id`
2. `sessions` — upsert on `session_id`
3. `handshake_events`, `migration_events`, `fallback_events`, `key_renewals` — insert, ignore conflicts on the id
4. `readings` — insert, ignore conflicts on `(sensor_id, timestamp)`

Four things to know:

**A session arrives twice.** Once when it opens, with `ended_at` null, and once when it
closes, with `ended_at` and `end_reason` filled in. Both rows repeat the real
`started_at`, so upserting on `session_id` is safe and the second write just completes the
row. A failed handshake produces an already-closed session in a single row, because
`handshake_events.session_id` is `NOT NULL` and needs something to point at.

A batch never names the same session twice. If a session opened and closed inside one
second, only the closed row is sent, so the upsert never has to write one row twice in a
single statement. The gateway's own session to FastAPI follows the same rule as the meters'
sessions: it is closed with `end_reason` `link_down` when the link drops, and that row
arrives in the first replayed batch after the link is back.

**Replays are not duplicates, and not new data either.** While FastAPI is down the gateway
buffers up to 900 batches (15 minutes) and drops the oldest beyond that. On reconnect it
sends them oldest first with `"replayed": true` before any current batch. Insert them the
same way; the conflict rules above make a repeat harmless.

**`delayed` readings are old.** A reading with `delayed: true` was held in a meter's
buffer during an outage and may be up to an hour older than `sent_at`. Order by
`timestamp`, not arrival.

**`rejected_readings`** counts readings the gateway refused that second (out of range,
duplicate second, timestamp too far off, or a meter claiming another meter's ID). It is a
health signal, not data.

## Commands going down

```json
{"type": "command", "command_id": "<uuid>", "target": "METER-003",
 "command": "request_migration", "params": {"to_mode": "pq_only"}}
```

`target` is a device ID or `all`. The gateway queues the command on that meter's own
session and the meter acknowledges it; the acknowledgement is logged at the gateway, not
forwarded, so the dashboard should read the result from the next batch's device table.

| Command | Params | Group |
|---|---|---|
| `request_migration` | `to_mode`: `classical`, `hybrid`, `pq_only` | protocol |
| `renew_keys` | — | protocol |
| `start`, `stop` | — | simulator |
| `force_legacy` | `enabled`: bool | simulator |
| `simulate_outage` | `enabled`: bool | simulator |
| `simulate_mlkem_failure` | `reason`: string | simulator |

Protocol commands would exist in a real system. Simulator commands are demo only, and the
dashboard should keep them visibly separate.

## Policy going down

```json
{"type": "policy", "set_by": "dashboard",
 "policy": {"allow_classical_fallback": true,
            "allow_classical_only_meters": true,
            "min_required_mode": "classical"}}
```

These are the three columns of `gateway_policy`. Partial updates are fine; unknown keys
are ignored. The gateway applies a policy change to subsequent handshakes, not to sessions
already running, and it keeps the last policy it was told even while the cloud link is
down. It does not read the policy from the database, so the cloud should push the current
policy once after each `gateway_hello`.

## Live device and fallback fields

The backend migration `backend/migrations/20261115_gateway_ingest_fields.sql` adds the
live device state and fallback reason columns, so these fields are available from the
read API after restart as well as over the live stream.

| Field | Why it matters |
|---|---|
| `devices[].buffer_held` | `MeterData.bufferHeld` — how many readings a meter is holding right now |
| `devices[].next_renewal_at` | `MeterData.renewalIn` — can also be derived as last `key_renewals.renewed_at` plus an hour |
| `devices[].target_mode` | distinguishes "migrating to pq_only" from "sitting in hybrid" |
| `fallback_events[].reason` | reason code behind a fallback |

One field travels in every batch and has no column: `migration_events[].resulting_mode`,
the mode the meter is in after the attempt. It is `to_mode` when the migration succeeded
and `from_mode` when it failed, so the read API can derive it from `success`. The backend
ignores it on the way in.

The API exposes `GET /gateway/policy`, `PUT /gateway/policy` and `POST /gateway/commands`.
Policy changes are saved even when the gateway is disconnected and are sent after its next
`gateway_hello`. Commands require a live gateway connection.
