-- Base schema: the 8 tables and 4 enums from the "Database design" section of the
-- Design Documentation (Confluence, Group 8), matching app/db/models.py.
--
-- Apply with:  python scripts/setup_db.py   (from backend/)
-- Safe to run again: every statement checks whether its object already exists.
-- 20261115_gateway_ingest_fields.sql runs after this and adds the live device fields.

CREATE EXTENSION IF NOT EXISTS pgcrypto;  -- gen_random_uuid() on Postgres < 13

-- ── Enums ────────────────────────────────────────────────────────────────────
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'device_status') THEN
        CREATE TYPE device_status AS ENUM ('online', 'migrating', 'offline');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'crypto_mode') THEN
        CREATE TYPE crypto_mode AS ENUM ('classical', 'hybrid', 'pq_only');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'renewal_trigger') THEN
        CREATE TYPE renewal_trigger AS ENUM ('scheduled', 'operator');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'fallback_type') THEN
        CREATE TYPE fallback_type AS ENUM ('automatic', 'simulated', 'deliberate_rollback');
    END IF;
END
$$;

-- ── devices: identity and live state of each meter ──────────────────────────
CREATE TABLE IF NOT EXISTS devices (
    device_id        text PRIMARY KEY,                       -- METER-001 to METER-015
    display_name     text,                                   -- optional A–O label
    firmware_version text NOT NULL,
    status           device_status NOT NULL DEFAULT 'offline',
    current_mode     crypto_mode   NOT NULL DEFAULT 'classical',
    created_at       timestamptz   NOT NULL DEFAULT now(),
    updated_at       timestamptz   NOT NULL DEFAULT now()
);

-- ── readings: one row per meter per second ──────────────────────────────────
CREATE TABLE IF NOT EXISTS readings (
    sensor_id text         NOT NULL REFERENCES devices (device_id),
    timestamp timestamptz  NOT NULL,
    value     numeric(5,1) NOT NULL CHECK (value BETWEEN 200.0 AND 300.0),  -- watts
    delayed   boolean      NOT NULL DEFAULT false,
    PRIMARY KEY (sensor_id, timestamp)
);

-- Time-range queries and the per-meter "latest reading" lookup.
CREATE INDEX IF NOT EXISTS readings_sensor_timestamp_desc_idx
    ON readings (sensor_id, timestamp DESC);
-- Catch-up queries for readings sent after an outage.
CREATE INDEX IF NOT EXISTS readings_delayed_idx
    ON readings (timestamp) WHERE delayed;

-- ── sessions: meter-to-gateway and gateway-to-FastAPI ───────────────────────
CREATE TABLE IF NOT EXISTS sessions (
    session_id    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    participant_a text        NOT NULL,                      -- meter ID or 'GATEWAY'
    participant_b text        NOT NULL,                      -- 'GATEWAY' or 'FASTAPI'
    mode          crypto_mode NOT NULL,
    started_at    timestamptz NOT NULL DEFAULT now(),
    ended_at      timestamptz,
    end_reason    text                                       -- key_renewal, reconnect, rollback…
);

CREATE INDEX IF NOT EXISTS sessions_started_at_idx ON sessions (started_at DESC);

-- ── handshake_events: one row per handshake attempt ─────────────────────────
CREATE TABLE IF NOT EXISTS handshake_events (
    event_id       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id     uuid        NOT NULL REFERENCES sessions (session_id),
    device_id      text        REFERENCES devices (device_id),  -- null for gateway-to-FastAPI
    modes_offered  text[]      NOT NULL,
    mode_agreed    crypto_mode NOT NULL,
    success        boolean     NOT NULL,
    failure_reason text,
    occurred_at    timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS handshake_events_occurred_at_idx ON handshake_events (occurred_at DESC);

-- ── migration_events: per-device migration attempts ─────────────────────────
CREATE TABLE IF NOT EXISTS migration_events (
    event_id       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    device_id      text        NOT NULL REFERENCES devices (device_id),
    from_mode      crypto_mode NOT NULL,
    to_mode        crypto_mode NOT NULL,
    success        boolean     NOT NULL,
    failure_reason text,
    occurred_at    timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS migration_events_occurred_at_idx ON migration_events (occurred_at DESC);

-- ── fallback_events: every classical fallback, shown as a dashboard alert ───
CREATE TABLE IF NOT EXISTS fallback_events (
    event_id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    device_id          text          REFERENCES devices (device_id),  -- null for gateway-level
    session_id         uuid          NOT NULL REFERENCES sessions (session_id),
    fallback_type      fallback_type NOT NULL,
    occurred_at        timestamptz   NOT NULL DEFAULT now(),
    alert_acknowledged boolean       NOT NULL DEFAULT false
);

CREATE INDEX IF NOT EXISTS fallback_events_alert_idx
    ON fallback_events (alert_acknowledged, occurred_at DESC);

-- ── key_renewals: in-place key exchanges ────────────────────────────────────
CREATE TABLE IF NOT EXISTS key_renewals (
    renewal_id   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id   uuid            NOT NULL REFERENCES sessions (session_id),
    renewed_at   timestamptz     NOT NULL DEFAULT now(),
    triggered_by renewal_trigger NOT NULL
);

-- ── gateway_policy: security policy the gateway enforces (latest row wins) ──
CREATE TABLE IF NOT EXISTS gateway_policy (
    policy_id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    allow_classical_fallback    boolean     NOT NULL DEFAULT true,
    allow_classical_only_meters boolean     NOT NULL DEFAULT true,
    min_required_mode           crypto_mode NOT NULL DEFAULT 'classical',
    set_at                      timestamptz NOT NULL DEFAULT now(),
    set_by                      text        NOT NULL DEFAULT 'system'  -- operator ID or 'system'
);

-- One default policy row on first deploy.
INSERT INTO gateway_policy (set_by)
SELECT 'system'
WHERE NOT EXISTS (SELECT 1 FROM gateway_policy);

-- ── Row level security ──────────────────────────────────────────────────────
-- FastAPI is the only client and connects as the table owner, which bypasses RLS.
-- Enabling RLS with no policies keeps Supabase's public REST API (anon key) out.
ALTER TABLE devices          ENABLE ROW LEVEL SECURITY;
ALTER TABLE readings         ENABLE ROW LEVEL SECURITY;
ALTER TABLE sessions         ENABLE ROW LEVEL SECURITY;
ALTER TABLE handshake_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE migration_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE fallback_events  ENABLE ROW LEVEL SECURITY;
ALTER TABLE key_renewals     ENABLE ROW LEVEL SECURITY;
ALTER TABLE gateway_policy   ENABLE ROW LEVEL SECURITY;
