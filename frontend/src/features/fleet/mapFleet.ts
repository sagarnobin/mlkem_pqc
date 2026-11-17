// Pure functions that turn backend rows into the dashboard's view models.
// Kept free of React so the rules are easy to read and test.

import type { CryptoMode, DeviceDto, FallbackEventDto, ReadingDto, SessionDto } from '../../api/types';
import type { EncryptionMode, MeterAction, MeterData, MeterStatus, SystemLink } from '../../types';

/** Readings shown in each meter's sparkline. */
export const SPARKLINE_POINTS = 15;

/** An "online" meter with no reading for this long is shown as offline. */
export const STALE_AFTER_MS = 30_000;

const MODE_LABEL: Record<CryptoMode, EncryptionMode> = {
  classical: 'Classical',
  hybrid: 'Hybrid',
  pq_only: 'ML-KEM',
};

const MODE_RANK: Record<CryptoMode, number> = { classical: 0, hybrid: 1, pq_only: 2 };

export function toEncryptionMode(mode: CryptoMode): EncryptionMode {
  return MODE_LABEL[mode];
}

export interface FleetSnapshot {
  devices: DeviceDto[];
  readings: ReadingDto[];
  /** Active gateway-to-FastAPI session, if the gateway is connected. */
  uplink: SessionDto | null;
  unacknowledgedFallbacks: FallbackEventDto[];
}

export interface FleetSummary {
  total: number;
  online: number;
  offline: number;
  migrating: number;
  modes: Record<EncryptionMode, number>;
  protectedEndToEnd: number;
  openFallbacks: number;
  bufferHeld: number;
  uplinkMode: EncryptionMode | null;
}

export interface FleetView {
  meters: MeterData[];
  summary: FleetSummary;
  links: readonly [SystemLink, SystemLink, SystemLink, SystemLink];
}

function formatClock(iso: string): string {
  return new Date(iso).toLocaleTimeString([], {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  });
}

function formatRenewal(iso: string | null, now: number): string {
  if (!iso) return '—';
  const remainingMs = new Date(iso).getTime() - now;
  if (Number.isNaN(remainingMs)) return '—';
  if (remainingMs <= 0) return 'due';
  const minutes = Math.floor(remainingMs / 60_000);
  return minutes < 1 ? 'in <1 min' : `in ${minutes} min`;
}

function formatAge(ms: number): string {
  const seconds = Math.round(ms / 1000);
  if (seconds < 120) return `${seconds} s`;
  const minutes = Math.round(seconds / 60);
  return minutes < 120 ? `${minutes} min` : `${Math.round(minutes / 60)} h`;
}

/**
 * The next migration step. The backend moves one step at a time
 * (classical → hybrid → pure ML-KEM), so the button offers the next step, not the end goal.
 */
function nextStepAction(device: DeviceDto): MeterAction | null {
  if (device.current_mode === 'classical') return 'Migrate to hybrid';
  if (device.current_mode === 'hybrid' && device.ml_kem_capable) return 'Migrate to ML-KEM';
  return null;
}

/** Group readings per meter, oldest first, keeping the newest SPARKLINE_POINTS. */
function groupReadings(readings: ReadingDto[]): Map<string, ReadingDto[]> {
  const bySensor = new Map<string, ReadingDto[]>();
  for (const reading of readings) {
    const list = bySensor.get(reading.sensor_id);
    if (list) list.push(reading);
    else bySensor.set(reading.sensor_id, [reading]);
  }
  for (const [sensor, list] of bySensor) {
    list.sort((a, b) => a.timestamp.localeCompare(b.timestamp));
    bySensor.set(sensor, list.slice(-SPARKLINE_POINTS));
  }
  return bySensor;
}

function latestFallbackByDevice(events: FallbackEventDto[]): Map<string, FallbackEventDto> {
  const byDevice = new Map<string, FallbackEventDto>();
  for (const event of events) {
    if (!event.device_id) continue;
    const known = byDevice.get(event.device_id);
    if (!known || event.occurred_at > known.occurred_at) byDevice.set(event.device_id, event);
  }
  return byDevice;
}

export function toMeter(
  device: DeviceDto,
  readings: ReadingDto[],
  fallback: FallbackEventDto | undefined,
  uplink: SessionDto | null,
  now: number,
): MeterData {
  const toGateway = toEncryptionMode(device.current_mode);
  const toCloud = uplink ? toEncryptionMode(uplink.mode) : null;
  const latest = readings.at(-1);
  // Show the time of the reading whose value is displayed, so watts and time always match.
  const lastReadingAt = latest?.timestamp ?? device.last_reading_at;
  // For staleness, trust whichever source has heard from the meter most recently.
  const heardAt = Math.max(
    latest ? new Date(latest.timestamp).getTime() : -Infinity,
    device.last_reading_at ? new Date(device.last_reading_at).getTime() : -Infinity,
  );
  const silentForMs = now - heardAt;
  const isStale = device.status === 'online' && silentForMs > STALE_AFTER_MS;

  let status: MeterStatus;
  let action: MeterAction | null;
  let exposureNote: string | undefined;
  let migrationNote: string | undefined;
  let offlineNote: string | undefined;

  if (device.status === 'offline' || isStale) {
    status = 'Offline';
    action = 'Waiting for link';
    exposureNote = 'Meter is not reporting';
    offlineNote = Number.isFinite(silentForMs)
      ? `No readings for ${formatAge(silentForMs)}.`
      : 'No readings received yet.';
  } else if (device.status === 'migrating') {
    status = 'Migrating';
    action = 'Migration running';
    exposureNote = 'Migration in progress';
    migrationNote = device.target_mode === device.current_mode
      ? 'Session renegotiation is underway.'
      : `Moving from ${toGateway} to ${toEncryptionMode(device.target_mode)}.`;
  } else if (fallback) {
    status = 'Fallback';
    action = nextStepAction(device);
    exposureNote = `Fallback (${fallback.fallback_type.replace('_', ' ')})${
      fallback.reason ? `: ${fallback.reason.replaceAll('_', ' ')}` : ''
    }`;
  } else if (MODE_RANK[device.current_mode] < MODE_RANK[device.target_mode]) {
    status = 'Downgrade';
    action = nextStepAction(device);
    exposureNote = `Running ${toGateway}, target is ${toEncryptionMode(device.target_mode)}`;
  } else if (device.current_mode === 'classical') {
    status = 'Not migrated';
    action = nextStepAction(device);
    exposureNote = 'Meter connection is not yet migrated';
  } else {
    status = 'Protected';
    action = nextStepAction(device);
  }

  const cloudSafe = toCloud !== null && toCloud !== 'Classical';
  const protectedEndToEnd = status === 'Protected' && cloudSafe;
  if (status === 'Protected' && !cloudSafe) {
    exposureNote = toCloud === null ? 'Gateway uplink is not connected' : 'Cloud connection is not yet migrated';
  }

  return {
    id: device.device_id,
    status,
    watts: status === 'Offline' ? null : (latest?.value ?? null),
    lastSeen: lastReadingAt ? formatClock(lastReadingAt) : 'No signal',
    sparkline: readings.map((reading) => reading.value),
    toGateway,
    toCloud,
    protectedEndToEnd,
    exposureNote,
    firmware: device.firmware_version,
    renewalIn: status === 'Offline' ? 'paused' : formatRenewal(device.next_renewal_at, now),
    bufferHeld: device.buffer_held,
    action,
    // The API refuses a rollback while a meter is offline or migrating, or already classical.
    canRollBack: status !== 'Offline' && status !== 'Migrating' && device.current_mode !== 'classical',
    migrationNote,
    offlineNote,
  };
}

function summarize(meters: MeterData[], snapshot: FleetSnapshot): FleetSummary {
  const modes: Record<EncryptionMode, number> = { 'ML-KEM': 0, Hybrid: 0, Classical: 0 };
  let offline = 0;
  let migrating = 0;
  let protectedEndToEnd = 0;
  let bufferHeld = 0;
  for (const meter of meters) {
    modes[meter.toGateway] += 1;
    if (meter.status === 'Offline') offline += 1;
    if (meter.status === 'Migrating') migrating += 1;
    if (meter.protectedEndToEnd) protectedEndToEnd += 1;
    bufferHeld += meter.bufferHeld;
  }
  return {
    total: meters.length,
    online: meters.length - offline,
    offline,
    migrating,
    modes,
    protectedEndToEnd,
    openFallbacks: snapshot.unacknowledgedFallbacks.length,
    bufferHeld,
    uplinkMode: snapshot.uplink ? toEncryptionMode(snapshot.uplink.mode) : null,
  };
}

function buildLinks(meters: MeterData[], summary: FleetSummary): FleetView['links'] {
  const liveModes = new Set(meters.filter((m) => m.status !== 'Offline').map((m) => m.toGateway));
  const meterMode: SystemLink['mode'] = liveModes.size === 1 ? [...liveModes][0] : 'Mixed';
  const meterDetail = liveModes.size === 0
    ? 'No meters connected'
    : `${summary.online} of ${summary.total} meters connected`;

  return [
    { label: 'Meter ↔ gateway', detail: meterDetail, mode: meterMode, direction: 'bidirectional' },
    {
      label: 'Gateway ↔ API',
      detail: summary.uplinkMode ? `${summary.uplinkMode} uplink active` : 'Gateway not connected',
      mode: summary.uplinkMode ?? 'External',
      direction: 'bidirectional',
    },
    { label: 'API ↔ database', detail: 'Data reads and writes', mode: 'TLS', direction: 'bidirectional' },
    { label: 'Dashboard ↔ API', detail: 'Live data and user actions', mode: 'External', direction: 'bidirectional' },
  ];
}

export function buildFleetView(snapshot: FleetSnapshot, now: number = Date.now()): FleetView {
  const readingsBySensor = groupReadings(snapshot.readings);
  const fallbacks = latestFallbackByDevice(snapshot.unacknowledgedFallbacks);
  const meters = snapshot.devices.map((device) =>
    toMeter(
      device,
      readingsBySensor.get(device.device_id) ?? [],
      fallbacks.get(device.device_id),
      snapshot.uplink,
      now,
    ),
  );
  const summary = summarize(meters, snapshot);
  return { meters, summary, links: buildLinks(meters, summary) };
}
