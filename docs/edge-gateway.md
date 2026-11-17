# Edge and gateway

The 15 simulated meters and the gateway that terminates their sessions. Built against the
edge section of the PQC Migration System Specification.

## Running it

Three terminals, from the repository root. The first run creates `pki/` with a local CA
and a certificate per meter.

```bash
python -m gateway.devcloud --port 8000          # stub FastAPI, until /ws/gateway exists
python -m gateway --cloud-url ws://127.0.0.1:8000/ws/gateway
python -m edge
```

Setup once:

```bash
python -m venv .venv && . .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install -e shared -e edge -e gateway
```

`scripts/run_all.ps1` and `scripts/run_all.sh` start all three for you.

The edge terminal takes controls. `help` lists them:

```
list                         one line per meter
start | stop <target>        begin or end a meter's readings
legacy <target> [on|off]     behave as classical only
outage <target> [on|off]     cut the link, so readings buffer
migrate <target> [mode]      move to hybrid or pq_only
rollback <target>            back to classical, logged as a deliberate rollback
failkem <target> [reason]    next ML-KEM handshake fails, then falls back
renew <target>               renew session keys now
```

`<target>` is `METER-003`, `3`, or `all`. The same commands arrive from the dashboard
through FastAPI and the gateway, and take exactly the same path.

A demo that shows the whole story:

```
migrate 1 hybrid            # classical to hybrid
migrate 2 pq_only           # classical to pure ML-KEM
outage 3 on                 # watch METER-003 go offline and its buffer grow
outage 3 off                # watch the catch-up arrive marked delayed
failkem 4                   # arm a failure
migrate 4 pq_only           # it fails, falls back, and stays online on classical
rollback 1                  # hybrid back to classical, logged as deliberate
```

## What each process does

**Edge** (`edge/`). One process, 15 `Meter` objects, one clock. Each meter generates one
reading per second (200.0 to 300.0 W, one decimal, UTC to the second), holds its own
state, mode, buffer and keys, and runs its own session to the gateway. When the link is
down it buffers up to 3,600 readings, drops the oldest beyond that, and after reconnecting
sends them oldest first marked `delayed`.

**Gateway** (`gateway/`). Terminates all 15 sessions, each with its own keys and record
counter. It decrypts every reading, checks it, groups one second of them into one table,
and sends that to FastAPI over the single session it dials. Commands come back down the
same socket and go out on the right meter's session.

**Shared** (`shared/`). The KEM, the record layer, the identity, the handshake and the
data models. One definition of each, used by both processes and available to the backend.

## The cryptography

| | |
|---|---|
| Key exchange | ML-KEM-768 — 1,184 byte public key, 1,088 byte ciphertext |
| Library | liboqs when importable, otherwise kyber-py (pure Python, FIPS 203) |
| Modes | classical (X25519), hybrid (X25519 + ML-KEM), pq_only (ML-KEM) |
| Authentication | ECDSA P-256 certificates from a local CA, both directions |
| Data | AES-256-GCM, one counter per record, per direction |
| Key schedule | HKDF-SHA256 over the mode's secrets, salted with both nonces |
| Renewal | fresh key exchange on the same connection every hour |

The spec suggests liboqs. It has no PyPI wheel and builds from source on first import, so
it needs cmake and a C compiler; kyber-py installs with pip alone and produces identical
key and ciphertext sizes. `pqc_common.crypto.kem` prefers liboqs and falls back silently.
Force one with `PQC_KEM_BACKEND=liboqs` or `PQC_KEM_BACKEND=kyber-py`.

Hybrid feeds X25519 and ML-KEM secrets into the same HKDF, in that order, so breaking
either one alone does not give up the session.

### The handshake

The meter always starts it. The seven steps are the spec's seven steps, in
`shared/src/pqc_common/protocol/handshake.py`.

The running transcript starts with the meter's list of offered modes, and the gateway's
signature in step 4 covers that transcript. Editing the list to force classical therefore
breaks the signature, which is the defence against a downgrade attack. There is a test for
exactly that (`test_editing_the_offered_modes_breaks_the_signature`).

### Migration and fallback

Both are always a new session in a different mode, never a change inside a live one.

- **Migration** opens the new session first and closes the old one only once it is up. A
  failed migration costs nothing: the meter is still on the session it had, and a failed
  `migration_event` is logged with a reason.
- **Automatic fallback** happens when ML-KEM will not start and the gateway's policy
  allows classical. The meter continues on classical and logs a fallback with the reason.
- **Simulated fallback** is the same path, armed per meter by `failkem`, and logged as
  `simulated` rather than `automatic`.
- **Deliberate rollback** is an operator pushing a meter down the ladder. It logs a
  migration and a `deliberate_rollback` fallback, so the dashboard can tell it apart from
  a failure.

## Validation at the gateway

Every reading is checked after it is decrypted. Rejects are counted into the batch's
`rejected_readings` and logged with a reason:

| Check | Reason code |
|---|---|
| 200 to 300 watts | `value_out_of_range` |
| not more than 5s ahead of the gateway | `timestamp_out_of_range` |
| not more than an hour and a minute old | `timestamp_out_of_range` |
| that second not already seen from that meter | `duplicate_reading` |
| `sensor_id` matches the session's meter | `wrong_sensor_id` |

The last one matters: the session proves which meter is talking, so a mismatch is a meter
claiming to be another one.

## Outages

| Failure | What happens |
|---|---|
| Meter to gateway down | the meter keeps generating, buffers up to an hour, then sends oldest first marked `delayed` |
| Gateway to FastAPI down | the gateway keeps accepting meter data and buffers 900 batches (15 minutes), dropping the oldest, and keeps the last policy it was told |
| Either side returns | a full new handshake, never a resumed session |

The 900-batch figure answers one of the spec's open questions and is a choice, not a
measurement: 15 minutes at one batch per second, about 13,500 readings. `--buffer-batches`
changes it.

## Tests

```bash
python -m pytest shared/tests edge/tests gateway/tests
```

50 tests, about a minute and a half. `gateway/tests/test_end_to_end.py` runs a real fleet against a
real gateway over real sockets and checks migration, the outage catch-up, a simulated
ML-KEM failure, a rollback, key renewal and a policy refusal end to end. It also fails a
migration from hybrid to `pq_only`, which must not count as a fallback, and brings a
hybrid meter back from an outage with ML-KEM failing, once with classical fallback allowed
and once with it forbidden. The fallback policy those tests hold is in `docs/decisions.md`.

`gateway/tests/test_batching_and_cloud_commands.py` covers the cloud's side of the gateway:
15 meters fill one batch of 15 readings every second in classical, hybrid and `pq_only`, a
`request_migration` command sent down the gateway's own ML-KEM session moves a meter from
classical to `pq_only` while its neighbour stays classical, and the logs name the meter,
the mode and whether each handshake was attempted, succeeded or failed. One meter is also
walked up the ladder and back down by its ID (classical, hybrid, `pq_only`, hybrid,
classical) with every step reported, and a step down that the policy forbids is refused,
reported with its reason, and leaves the meter on the session it had.

`gateway/tests/test_session_rows.py` holds the gateway to one row per session per batch,
including the single closed row a failed handshake leaves, and checks that the gateway
closes its own session to FastAPI when that link drops.

## Not done here

- The FastAPI side of the uplink. See `docs/gateway-cloud-contract.md`.
- ML-DSA for authentication. Classical ECDSA is a known limit, written down in the spec.
- Hybrid to pure ML-KEM promotion rules. Still an open question: today an operator or the
  dashboard decides, one meter at a time.
