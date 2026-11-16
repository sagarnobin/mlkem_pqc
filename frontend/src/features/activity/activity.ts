// The "System activity" timeline: outages, recoveries, buffering and security events.
//
// Events come from three places:
//  - history, loaded once over REST: uplink sessions, migrations, fallbacks
//  - comparing one fleet snapshot with the next, which works whether the data was pushed
//    or polled: meters going offline or online, meter buffers, mode changes, the uplink,
//    new fallbacks
//  - live feed messages that carry something a snapshot does not: gateway replays after a
//    cloud outage, and failed migrations

import type { LiveMessage } from '../../api/liveFeed';
import type { CryptoMode, FallbackEventDto, MigrationEventDto, SessionDto } from '../../api/types';
import type { FleetSnapshot } from '../fleet/mapFleet';

export type ActivityTone = 'ok' | 'warn' | 'alert' | 'info';

export type ActivityKind = 'outage' | 'recovery' | 'buffer' | 'migration' | 'fallback';

export interface ActivityEvent {
  id: string; // stable, so the same event from two sources is shown once
  at: string; // ISO 8601
  kind: ActivityKind;
  tone: ActivityTone;
  title: string;
  detail?: string;
  deviceId?: string;
}

/** Most events the timeline keeps. */
export const ACTIVITY_LIMIT = 60;

const MODE_LABEL: Record<CryptoMode | 'plain', string> = {
  classical: 'Classical',
  hybrid: 'Hybrid',
  pq_only: 'ML-KEM',
  plain: 'plain',
};

const END_REASON: Record<string, string> = {
  link_down: 'connection lost',
  gateway_shutdown: 'gateway shut down',
  record_authentication_failed: 'record authentication failed',
};

function describeReason(reason: string | null | undefined): string | undefined {
  if (!reason) return undefined;
  return END_REASON[reason] ?? reason.replace(/_/g, ' ');
}

function duration(fromIso: string, toIso: string): string {
  const seconds = Math.max(0, Math.round((Date.parse(toIso) - Date.parse(fromIso)) / 1000));
  if (seconds < 90) return `${seconds} s`;
  const minutes = Math.round(seconds / 60);
  return minutes < 90 ? `${minutes} min` : `${Math.round(minutes / 60)} h`;
}

// ---- events from one source row ------------------------------------------------------------

function uplinkEvents(session: Pick<SessionDto, 'session_id' | 'mode' | 'started_at' | 'ended_at' | 'end_reason'>): ActivityEvent[] {
  const events: ActivityEvent[] = [
    {
      id: `uplink-up:${session.session_id}`,
      at: session.started_at,
      kind: 'recovery',
      tone: 'ok',
      title: 'Gateway uplink established',
      detail: `${MODE_LABEL[session.mode]} session to the API`,
    },
  ];
  if (session.ended_at) {
    events.push({
      id: `uplink-down:${session.session_id}`,
      at: session.ended_at,
      kind: 'outage',
      tone: 'alert',
      title: 'Gateway uplink lost',
      detail: [describeReason(session.end_reason), `was up ${duration(session.started_at, session.ended_at)}`]
        .filter(Boolean)
        .join(' · '),
    });
  }
  return events;
}

function migrationEvent(event: MigrationEventDto): ActivityEvent {
  const route = `${MODE_LABEL[event.from_mode]} → ${MODE_LABEL[event.to_mode]}`;
  return event.success
    ? {
        id: `migration:${event.event_id}`,
        at: event.occurred_at,
        kind: 'migration',
        tone: 'ok',
        title: `${event.device_id} migrated`,
        detail: route,
        deviceId: event.device_id,
      }
    : {
        id: `migration:${event.event_id}`,
        at: event.occurred_at,
        kind: 'migration',
        tone: 'warn',
        title: `${event.device_id} migration failed`,
        detail: [route, describeReason(event.failure_reason)].filter(Boolean).join(' · '),
        deviceId: event.device_id,
      };
}

function fallbackEvent(event: FallbackEventDto): ActivityEvent {
  return {
    id: `fallback:${event.event_id}`,
    at: event.occurred_at,
    kind: 'fallback',
    tone: 'alert',
    title: `${event.device_id ?? 'A meter'} fell back`,
    detail: [event.fallback_type.replace(/_/g, ' '), describeReason(event.reason)].filter(Boolean).join(' · '),
    deviceId: event.device_id ?? undefined,
  };
}

// ---- history ---------------------------------------------------------------------------------

export interface ActivityHistory {
  uplinkSessions: SessionDto[];
  migrations: MigrationEventDto[];
  fallbacks: FallbackEventDto[];
}

export function historyEvents(history: ActivityHistory): ActivityEvent[] {
  return [
    ...history.uplinkSessions.flatMap(uplinkEvents),
    ...history.migrations.map(migrationEvent),
    ...history.fallbacks.map(fallbackEvent),
  ];
}

// ---- comparing snapshots ---------------------------------------------------------------------

/**
 * What changed between two snapshots. `at` stamps events that carry no time of their own.
 * Ids include the time, so a meter that drops twice shows twice.
 */
export function snapshotEvents(previous: FleetSnapshot, next: FleetSnapshot, at: string): ActivityEvent[] {
  const events: ActivityEvent[] = [];
  const before = new Map(previous.devices.map((device) => [device.device_id, device]));

  for (const device of next.devices) {
    const old = before.get(device.device_id);
    if (!old) continue;
    const id = device.device_id;

    if (old.status !== 'offline' && device.status === 'offline') {
      events.push({
        id: `offline:${id}:${at}`, at, kind: 'outage', tone: 'alert', deviceId: id,
        title: `${id} went offline`,
        detail: device.last_reading_at ? `last reading ${new Date(device.last_reading_at).toLocaleTimeString([], { hour12: false })}` : undefined,
      });
    } else if (old.status === 'offline' && device.status !== 'offline') {
      events.push({
        id: `online:${id}:${at}`, at, kind: 'recovery', tone: 'ok', deviceId: id,
        title: `${id} back online`,
      });
    }

    if (old.buffer_held === 0 && device.buffer_held > 0) {
      events.push({
        id: `buffering:${id}:${at}`, at, kind: 'buffer', tone: 'warn', deviceId: id,
        title: `${id} is catching up on buffered readings`,
        detail: `${device.buffer_held} reading${device.buffer_held === 1 ? '' : 's'} kept while it could not reach the gateway`,
      });
    } else if (old.buffer_held > 0 && device.buffer_held === 0) {
      events.push({
        id: `flushed:${id}:${at}`, at, kind: 'recovery', tone: 'ok', deviceId: id,
        title: `${id} delivered its buffered readings`,
        detail: `${old.buffer_held} held at the last count`,
      });
    }

    // Successful migrations also arrive as migration rows; this covers polling, where only
    // the device row is seen. Failed ones never change the mode.
    if (old.current_mode !== device.current_mode && device.status !== 'offline') {
      events.push({
        id: `mode:${id}:${device.current_mode}:${at}`, at, kind: 'migration', tone: 'info', deviceId: id,
        title: `${id} now ${MODE_LABEL[device.current_mode]}`,
        detail: `was ${MODE_LABEL[old.current_mode]}`,
      });
    }
  }

  events.splice(0, events.length, ...groupFleetWide(events, at));

  if (previous.uplink && !next.uplink) {
    events.push({
      id: `uplink-down:${previous.uplink.session_id}`, at, kind: 'outage', tone: 'alert',
      title: 'Gateway uplink lost',
      detail: 'the gateway is not connected to the API',
    });
  } else if (next.uplink && previous.uplink?.session_id !== next.uplink.session_id) {
    events.push(...uplinkEvents({ ...next.uplink, ended_at: null }));
  }

  const knownFallbacks = new Set(previous.unacknowledgedFallbacks.map((event) => event.event_id));
  for (const event of next.unacknowledgedFallbacks) {
    if (!knownFallbacks.has(event.event_id)) events.push(fallbackEvent(event));
  }

  return events;
}

/** When this many meters change the same way at once, show one row, not one per meter. */
const GROUP_FROM = 3;

const GROUP_TITLE: Record<string, (n: number) => string> = {
  offline: (n) => `${n} meters went offline`,
  online: (n) => `${n} meters back online`,
  buffering: (n) => `${n} meters catching up on buffered readings`,
  flushed: (n) => `${n} meters delivered their buffered readings`,
};

/**
 * Collapse per-meter events of one kind into one row when many meters change together, as
 * when the gateway restarts and every meter reconnects and flushes its buffer.
 */
function groupFleetWide(events: ActivityEvent[], at: string): ActivityEvent[] {
  const groups = new Map<string, ActivityEvent[]>();
  for (const event of events) {
    const group = event.id.split(':')[0];
    if (group in GROUP_TITLE) groups.set(group, [...(groups.get(group) ?? []), event]);
  }
  const result: ActivityEvent[] = [];
  const emitted = new Set<string>();
  for (const event of events) {
    const group = event.id.split(':')[0];
    const members = groups.get(group);
    if (!members || members.length < GROUP_FROM) {
      result.push(event);
      continue;
    }
    if (emitted.has(group)) continue;
    emitted.add(group);
    const ids = members.map((member) => member.deviceId).filter(Boolean);
    result.push({
      id: `${group}-many:${at}`,
      at,
      kind: event.kind,
      tone: event.tone,
      title: GROUP_TITLE[group](members.length),
      detail: ids.length <= 6 ? ids.join(', ') : `${ids.slice(0, 4).join(', ')} and ${ids.length - 4} more`,
    });
  }
  return result;
}

// ---- live feed only --------------------------------------------------------------------------

/** Tracks a run of replayed batches, so a replay shows as a start and an end, not 100 rows. */
export interface ReplayState {
  replaying: boolean;
  startedAt: string | null;
  batches: number;
}

export const IDLE_REPLAY: ReplayState = { replaying: false, startedAt: null, batches: 0 };

export function messageEvents(
  message: LiveMessage,
  replay: ReplayState,
): { events: ActivityEvent[]; replay: ReplayState } {
  if (message.type === 'telemetry') {
    // gateway_buffer_held on a replayed batch is its place in the buffer, not the total,
    // so the count is only known once the run ends.
    const { replayed, batch_id: batchId, sent_at: sentAt } = message.payload;
    if (replayed && !replay.replaying) {
      return {
        events: [{
          id: `replay-start:${batchId}`, at: message.timestamp, kind: 'buffer', tone: 'warn',
          title: 'Gateway replaying buffered batches',
          detail: `held while the API was unreachable, oldest from ${new Date(sentAt).toLocaleTimeString([], { hour12: false })}`,
        }],
        replay: { replaying: true, startedAt: message.timestamp, batches: 1 },
      };
    }
    if (replayed) return { events: [], replay: { ...replay, batches: replay.batches + 1 } };
    if (replay.replaying) {
      return {
        events: [{
          id: `replay-end:${batchId}`, at: message.timestamp, kind: 'recovery', tone: 'ok',
          title: 'Gateway caught up',
          detail: `${replay.batches} buffered batch${replay.batches === 1 ? '' : 'es'} delivered`,
        }],
        replay: IDLE_REPLAY,
      };
    }
    return { events: [], replay };
  }

  if (message.type === 'migration_completed' && message.payload.success === false) {
    return { events: [migrationEvent(message.payload as unknown as MigrationEventDto)], replay };
  }

  return { events: [], replay };
}

// ---- the list --------------------------------------------------------------------------------

function time(event: ActivityEvent): number {
  const parsed = Date.parse(event.at);
  return Number.isNaN(parsed) ? 0 : parsed;
}

/** At the same instant, what broke is listed above what came up, e.g. a session that opened
 *  and closed in the same moment reads "lost" on top, not "established". */
const SAME_TIME_RANK: Record<ActivityKind, number> = {
  outage: 2,
  fallback: 2,
  migration: 1,
  buffer: 1,
  recovery: 0,
};

/** Add events, newest first, without duplicates, keeping at most ACTIVITY_LIMIT. */
export function mergeActivity(current: ActivityEvent[], incoming: ActivityEvent[]): ActivityEvent[] {
  if (!incoming.length) return current;
  const byId = new Map(current.map((event) => [event.id, event]));
  for (const event of incoming) if (!byId.has(event.id)) byId.set(event.id, event);
  return [...byId.values()]
    .sort((a, b) => time(b) - time(a) || SAME_TIME_RANK[b.kind] - SAME_TIME_RANK[a.kind])
    .slice(0, ACTIVITY_LIMIT);
}
