// Messages pushed by WS /ws/dashboard (backend/app/ws/dashboard.py) and how each one
// changes the dashboard's fleet snapshot. Every message is {type, timestamp, payload}.

import type { FleetSnapshot } from '../features/fleet/mapFleet';
import type { CryptoMode, DeviceDto, FallbackEventDto, ReadingDto, SessionDto } from './types';

export const LIVE_PROTOCOL_VERSION = 1;

export interface GatewayStatusPayload {
  connected: boolean;
  uplink_mode: CryptoMode | 'plain' | null;
}

export interface TelemetryPayload {
  batch_id: string;
  sequence: number;
  sent_at: string;
  replayed: boolean;
  gateway_buffer_held: number;
  rejected_readings: number;
  readings: ReadingDto[];
  devices: DeviceDto[]; // the whole fleet, every batch
}

/** A session row as the gateway sends it: like SessionDto, without the derived `active`. */
export type SessionChangedPayload = Omit<SessionDto, 'active'>;

export type LiveMessage =
  | { type: 'welcome'; timestamp: string; payload: { protocol_version: number; gateway: GatewayStatusPayload } }
  | { type: 'gateway_status'; timestamp: string; payload: GatewayStatusPayload }
  | { type: 'telemetry'; timestamp: string; payload: TelemetryPayload }
  | { type: 'session_changed'; timestamp: string; payload: SessionChangedPayload }
  | { type: 'fallback_occurred'; timestamp: string; payload: FallbackEventDto }
  | { type: 'handshake_result' | 'migration_completed' | 'key_renewal_done' | 'pong'; timestamp: string; payload: Record<string, unknown> }
  | { type: 'error'; timestamp: string; payload: { code: string; detail: string } };

export function parseLiveMessage(data: unknown): LiveMessage | null {
  if (typeof data !== 'string') return null;
  try {
    const message = JSON.parse(data) as Partial<LiveMessage>;
    if (typeof message?.type !== 'string' || typeof message.payload !== 'object' || message.payload === null) {
      return null;
    }
    return message as LiveMessage;
  } catch {
    return null;
  }
}

export interface ApplyResult {
  snapshot: FleetSnapshot;
  /** True when the message says something REST should re-read, e.g. a new gateway uplink. */
  resync: boolean;
}

const UPLINK_PEER = 'FASTAPI';

/**
 * Apply one pushed message to the snapshot. Pure: returns a new snapshot, or the same one
 * when nothing visible changed. `readingsWindowMs` bounds the readings kept for sparklines.
 */
export function applyLiveMessage(
  snapshot: FleetSnapshot,
  message: LiveMessage,
  readingsWindowMs: number,
  now: number = Date.now(),
): ApplyResult {
  switch (message.type) {
    case 'telemetry': {
      const { devices, readings } = message.payload;
      const known = new Map(snapshot.devices.map((device) => [device.device_id, device]));
      const cutoff = now - readingsWindowMs;
      return {
        snapshot: {
          ...snapshot,
          // Keep REST-only fields (created_at, updated_at) that the gateway does not send.
          devices: devices.length
            ? devices.map((device) => ({ ...known.get(device.device_id), ...device }))
            : snapshot.devices,
          readings: [...snapshot.readings, ...readings].filter(
            (reading) => Date.parse(reading.timestamp) >= cutoff,
          ),
        },
        resync: false,
      };
    }

    case 'session_changed': {
      const session = message.payload;
      if (session.participant_b !== UPLINK_PEER) return { snapshot, resync: false };
      if (session.ended_at === null) {
        return { snapshot: { ...snapshot, uplink: { ...session, active: true } }, resync: false };
      }
      if (snapshot.uplink?.session_id === session.session_id) {
        return { snapshot: { ...snapshot, uplink: null }, resync: false };
      }
      return { snapshot, resync: false };
    }

    case 'fallback_occurred': {
      const event = message.payload;
      if (event.alert_acknowledged) return { snapshot, resync: false };
      if (snapshot.unacknowledgedFallbacks.some((known) => known.event_id === event.event_id)) {
        return { snapshot, resync: false };
      }
      return {
        snapshot: { ...snapshot, unacknowledgedFallbacks: [event, ...snapshot.unacknowledgedFallbacks] },
        resync: false,
      };
    }

    case 'welcome':
    case 'gateway_status': {
      const gateway = message.type === 'welcome' ? message.payload.gateway : message.payload;
      // A gateway that is gone has no uplink, whatever the sessions table still says.
      if (!gateway.connected) {
        return { snapshot: snapshot.uplink ? { ...snapshot, uplink: null } : snapshot, resync: false };
      }
      // Connected: the uplink session row arrives in its next batch, but re-read to be sure.
      return { snapshot, resync: message.type === 'gateway_status' };
    }

    default:
      return { snapshot, resync: false };
  }
}
