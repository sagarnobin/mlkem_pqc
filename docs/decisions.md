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
