-- Apply once to the existing Supabase schema before connecting the gateway.
ALTER TABLE devices
    ADD COLUMN IF NOT EXISTS target_mode crypto_mode NOT NULL DEFAULT 'classical',
    ADD COLUMN IF NOT EXISTS ml_kem_capable boolean NOT NULL DEFAULT true,
    ADD COLUMN IF NOT EXISTS buffer_held integer NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS next_renewal_at timestamptz,
    ADD COLUMN IF NOT EXISTS session_id uuid,
    ADD COLUMN IF NOT EXISTS last_reading_at timestamptz;

ALTER TABLE fallback_events
    ADD COLUMN IF NOT EXISTS reason text;
