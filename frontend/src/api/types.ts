// Response shapes of the FastAPI read endpoints (backend/app/schemas).
// Timestamps arrive as ISO 8601 strings.

export type CryptoMode = 'classical' | 'hybrid' | 'pq_only';
export type DeviceStatus = 'online' | 'migrating' | 'offline';
export type FallbackType = 'automatic' | 'simulated' | 'deliberate_rollback';

export interface DeviceDto {
  device_id: string;
  display_name: string | null;
  firmware_version: string;
  status: DeviceStatus;
  current_mode: CryptoMode;
  target_mode: CryptoMode;
  ml_kem_capable: boolean;
  buffer_held: number;
  next_renewal_at: string | null;
  session_id: string | null;
  last_reading_at: string | null;
  created_at?: string; // REST only; not in pushed telemetry
  updated_at?: string;
}

export interface ReadingDto {
  sensor_id: string;
  timestamp: string;
  value: number; // watts
  delayed: boolean;
}

export interface ReadingsPageDto {
  items: ReadingDto[];
  count: number;
  limit: number;
  offset: number;
  has_more: boolean;
}

export interface SessionDto {
  session_id: string;
  participant_a: string; // meter ID or 'GATEWAY'
  participant_b: string; // 'GATEWAY' or 'FASTAPI'
  mode: CryptoMode;
  started_at: string;
  ended_at: string | null;
  end_reason: string | null;
  active: boolean;
}

export interface MigrationEventDto {
  event_id: string;
  device_id: string;
  from_mode: CryptoMode;
  to_mode: CryptoMode;
  success: boolean;
  failure_reason: string | null;
  occurred_at: string;
}

export interface FallbackEventDto {
  event_id: string;
  device_id: string | null;
  session_id: string;
  fallback_type: FallbackType;
  reason: string | null;
  occurred_at: string;
  alert_acknowledged: boolean;
}
