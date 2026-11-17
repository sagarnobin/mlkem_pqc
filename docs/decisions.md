# Decisions

The spec's own decision log is in `PQC Migration System Specification.docx`. This file
records the decisions taken while building the edge and the gateway, which the spec left
open or did not reach. Each one says whether it is settled or still worth an argument.

## Edge and gateway, 2026-11-15

| Decision | Standing |
|---|---|
| ML-KEM behind one interface, liboqs when it imports, kyber-py otherwise | settled, see below |
| Meter to gateway: TCP, one JSON object per frame behind a 4-byte length | settled |
| Gateway to FastAPI: one WebSocket the gateway dials, batches up and commands down | follows from the spec |
| The same ML-KEM handshake runs inside that WebSocket (`--uplink secure`) | settled, with `--uplink plain` as the integration step |
| Gateway buffer while FastAPI is away: 900 batches, 15 minutes, drop the oldest | a choice, answers an open question |
| Catch-up rate after a reconnect: 120 buffered readings per second per meter | a choice, nothing measured |
| A failed handshake gets its own already-closed session row | forced by the schema |
| A failed migration to a PQ mode also logs a fallback event | reading of the spec, see below |
| Key renewal travels as encrypted records inside the live session | settled |
| The edge terminal is a control surface, equal to the dashboard's commands | settled |

### Why not liboqs only

The spec suggests liboqs. It has no PyPI wheel: importing it builds liboqs from source,
which needs cmake and a C compiler. On this machine that attempt ended in
`FileNotFoundError: 'cmake'`.

kyber-py is pure-Python FIPS 203, installs with pip alone, and produces exactly the sizes
the spec quotes: a 1,184-byte public key and a 1,088-byte ciphertext, verified. Neither
library is a mock, so "real ML-KEM, not a mock" holds either way.

`pqc_common.crypto.kem` therefore picks liboqs when it is importable and kyber-py when it
is not, and `PQC_KEM_BACKEND` forces either. This is also the crypto-agility the spec asks
for: the KEM sits behind one interface with four methods.

### Why a failed migration also logs a fallback

The spec says a failed migration leaves the meter on its old session and logs a failed
migration. It separately says the Simulate ML-KEM failure control triggers the automatic
fallback path.

When a meter in classical mode tries to move up and ML-KEM will not start, both
descriptions fit: the migration failed, and the meter is carrying on with classical
because the new algorithm would not come up. So the gateway records both, a failed
`migration_event` and a `fallback_event` whose type is `simulated` when an operator armed
it and `automatic` otherwise. That also matches the shape of the seeded demo data in
`backend/scripts/seed_dummy.py`, where METER-009 has a failed handshake and a simulated
fallback.

A migration that fails between two PQ modes (hybrid to pure ML-KEM) logs only the failed
migration: nothing fell back, the meter is still protected.

### Still open

- **Hybrid to pure ML-KEM promotion.** Today an operator or the dashboard decides, one
  meter at a time. No automatic rule.
- **Fallback rate that counts as a spike.** The reason codes are in
  `pqc_common.protocol.messages.Reason`; what rate is suspicious is a dashboard question.
- **Three device fields have no column**: `buffer_held`, `next_renewal_at`, `target_mode`,
  plus `reason` on a fallback event. They travel in every batch. See
  `docs/gateway-cloud-contract.md`.
- **ML-DSA.** Authentication stays classical ECDSA, as the spec decided. The identity
  module is one file, so swapping the signature algorithm is contained.

## Dashboard and database, 2026-11-16

| Decision | Standing |
|---|---|
| The dashboard polls the REST API every 2 s until `/ws/dashboard` exists | replaced by the live feed below |
| The schema lives in the repo as `backend/migrations/*.sql`, applied by `scripts/setup_db.py` | settled |
| Base schema copied from the Design Documentation, with indexes and RLS added | settled, see below |
| A batch that repeats a session upserts only its last copy | forced by Postgres, kept as a guard now the gateway also de-duplicates |
| The suggested action on a meter card is the next migration step, not the final mode | follows from the backend |

### Why the schema moved into the repo

The tables were first created by hand in one Supabase project, so a new database had no
way to get them; the only migration in the repo altered tables it could not create.
`20261112_base_schema.sql` creates the 4 enums and 8 tables exactly as the Design
Documentation lists them, then `20261115_gateway_ingest_fields.sql` adds the live device
fields. Two additions go beyond the spec: indexes for the queries the API actually runs,
and row level security on every table. FastAPI connects as the table owner and is not
affected; RLS only shuts out Supabase's public REST API, which the spec says nothing
should use. `setup_db.py` records applied files in `schema_migrations`, so new schema
changes go in new files.

### Why sessions are de-duplicated before the upsert

A session that opens and closes within one second, which is every failed handshake and
some quick migrations, arrives twice in the same batch. Postgres refuses an
`INSERT … ON CONFLICT DO UPDATE` that touches one row twice, so the whole batch failed,
the gateway connection dropped, and the events in that batch were lost. The later copy is
the closed session, so it is the one kept. Devices get the same guard.

The gateway now sends each session once per batch as well (see the contract). The
backend keeps its own guard anyway, because it must not depend on every sender getting
this right: one repeated row would otherwise cost a whole batch of events.

### Why polling and not a WebSocket (at first)

The backend's only WebSocket, `/ws/gateway`, is the gateway's authenticated ML-KEM uplink
and is not something a browser can or should join. Until `/ws/dashboard` is built, the
dashboard asks for the fleet, the last minute of readings, the uplink session and open
fallbacks every 2 seconds. Batches arrive once a second, so the dashboard is at most about
2 seconds behind. Only `frontend/src/hooks/useLiveFleet.ts` depends on how data arrives.

## Dashboard live feed, 2026-11-16

| Decision | Standing |
|---|---|
| `/ws/dashboard` pushes saved batches; the dashboard never sends actions over it | settled, actions stay on REST |
| Only batches that were saved are pushed | settled |
| One bounded queue per dashboard; a dashboard that falls behind is closed with 1013 | a choice, the limit (256) is not measured |
| No replay after a reconnect: the dashboard reloads over REST | settled |
| The dashboard pings every 5 s and treats 12 s of silence as a dead socket | a choice |
| A disconnected gateway shows "No link" from `gateway_status`, not from the sessions table | settled |

### Why push only after saving

The feed and the REST API should never disagree. Broadcasting after `persist_batch`
means a dashboard that reloads over REST sees at least what the feed showed it. The cost is
the database round trip, a few milliseconds per batch.

### Why a queue per dashboard

Ingest calls the hub, so a slow browser must not be able to slow the gateway down.
Broadcasting only puts messages on each dashboard's queue and returns; each dashboard has
its own sender task. A dashboard that falls 256 messages behind (about two minutes) is
closed with code 1013 rather than buffered without limit. It reconnects and reloads.

### Why no replay

Replaying missed messages would need a log with positions per dashboard. The REST API
already answers "what is the state now", so a reconnecting dashboard asks it, then follows
the feed again. Messages in the gap between the two are covered by the next batch, which
always carries the whole fleet.

### Why the gateway status comes from the socket

A gateway that is killed never closes its uplink session row, so the sessions table showed
it as connected until something else closed it. FastAPI knows the moment the gateway's
socket ends, and now tells the dashboards with `gateway_status`.


## System activity timeline, 2026-11-16

| Decision | Standing |
|---|---|
| Events are worked out in the browser, by comparing one fleet snapshot with the next | a choice, see below |
| Meter offline and online events exist only while a dashboard is open and the gateway uplink is up | follows from the schema |
| A gateway replay shows as a start and an end, not one row per batch | settled |
| Three or more meters changing the same way at once show as one row | a choice, keeps a gateway restart from filling the timeline |
| A simulated meter outage can only be ended from the edge CLI | follows from the design |

### Why the browser works out the events

The backend stores sessions, migrations and fallbacks, but no row for "meter went
offline" or "gateway is replaying". Adding an events table would mean a schema change and a
new writer in ingest. Every batch already carries the whole fleet, so comparing two
snapshots finds the same transitions, and it works the same whether the data was pushed or
polled. The cost: a meter outage that started and ended while no dashboard was open does not
appear in the history. If the history matters for the customer report (SCRUM-35), a
`device_status_events` table filled by ingest is the next step.

While the uplink is down, the gateway's buffered batches point at its live device state, so
when they are replayed they all carry the state at replay time. Changes during the outage
show once, stamped when the replay reached the dashboard, and a meter that dropped and came
back during the outage does not show at all.

Pushed changes are stamped with the server's send time, polled ones with the browser's
clock. A REST resync that raced a pushed batch keeps the live devices, so it never rolls the
fleet back for a moment and logs a phantom recovery.

### Why a replay has no count at the start

On a replayed batch, `gateway_buffer_held` is that batch's place in the buffer, not how many
are waiting. The first replayed batch always says 1. So the start of a replay shows only
when the oldest batch was sent, and the count comes when it ends.

### Why an outage cannot be ended from the API

`POST /devices/{id}/simulate-outage` cuts the meter's link to the gateway. Commands reach a
meter over that same link, so a restore sent through the API waits at the gateway forever.
Ending the outage belongs to the edge terminal, which is the meter's own control surface.


## Fallback policy, 2026-11-17

The migration ticket left the fallback policy to the team. The decision is to keep what the
edge and the gateway already do, with no new behaviour: **availability first**. A meter does
not stop reporting because ML-KEM would not start, and every time it ends up on a weaker
mode than was asked for, that is recorded where the backend can see it.

| Situation | What the meter does | What is recorded |
|---|---|---|
| A migration fails, up or down | Stays on its current session and mode. No retry until someone asks again | A failed `migration_event` with the reason; `resulting_mode` is the mode it was in |
| A classical meter is asked to move up and ML-KEM will not start | Carries on in classical | The failed migration, a failed handshake, and a `fallback_event`: `simulated` when an operator armed the failure, `automatic` otherwise |
| A migration fails between hybrid and pure ML-KEM | Stays in the protected mode it had | The failed migration only: nothing fell back |
| A meter with no session (start, or back from an outage) cannot open hybrid or pure ML-KEM | Opens a classical session instead | A failed handshake and a `fallback_event`, typed as above |
| An operator moves a meter down the ladder | Moves, on a new session | A successful migration and a `deliberate_rollback` fallback |
| The gateway policy refuses the attempt | Keeps the session it has | A failed migration with the policy's reason code, and no fallback event |

Classical fallback is allowed by default. The gateway policy can tighten that, at start
(`--no-classical-fallback`, `--min-mode`, `--no-classical-only-meters`) or live through
`PUT /gateway/policy`:

- `allow_classical_fallback: false` stops a meter that has been protected from coming back
  in classical. Its step down is refused with `classical_not_allowed`, and a meter coming
  back from an outage keeps retrying the mode it had instead of dropping.
- `min_required_mode` sets a floor. A meter that offers nothing at or above it is refused
  with `policy_requires_pq`.
- `allow_classical_only_meters: false` refuses a meter that can only do classical.

### What this costs

A session that fell back to classical is not quantum-safe until the meter is migrated
again. Nothing moves it back up automatically, which is why every fallback is an event with
a type and a reason.

The strict settings trade the other way. A meter that cannot meet the policy stays offline
and keeps retrying, so its readings wait in its own buffer rather than travel on a weaker
session.

### Where each rule is tested

- Failed migration, fallback on the way up: `test_a_simulated_mlkem_failure_falls_back_to_classical`
- Failure between hybrid and pure ML-KEM: `test_a_failure_between_hybrid_and_pure_mlkem_is_not_a_fallback`
- Fallback on reconnect, allowed and forbidden: `test_a_meter_coming_back_falls_back_to_classical_when_mlkem_will_not_start`
  and `test_with_classical_fallback_forbidden_a_meter_coming_back_retries_its_own_mode`
- Rollback: `test_a_rollback_is_logged_as_a_deliberate_fallback` and the ladder test in
  `test_batching_and_cloud_commands.py`
- Refused step down: `test_a_step_down_the_policy_forbids_is_refused_and_reported`
- Floor and classical-only refusals: `test_a_policy_floor_refuses_a_classical_meter` and
  `gateway/tests/test_policy_and_validation.py`
