import { useCallback, useEffect, useRef, useState } from 'react';
import { api, DASHBOARD_WS_URL } from '../api/client';
import { applyLiveMessage, parseLiveMessage } from '../api/liveFeed';
import {
  historyEvents,
  IDLE_REPLAY,
  mergeActivity,
  messageEvents,
  snapshotEvents,
  type ActivityEvent,
} from '../features/activity/activity';
import { buildFleetView, type FleetSnapshot, type FleetView } from '../features/fleet/mapFleet';

/** REST polling interval while the live feed is down. Batches arrive once a second. */
export const DEFAULT_POLL_MS = 2_000;

/** While the live feed is up, re-read everything over REST this often, to pick up changes
 *  made outside the feed (an acknowledged alert, a reseeded database). */
const RESYNC_MS = 30_000;

/** How far back to keep readings for the sparklines. Generous to absorb small clock skew. */
const READINGS_WINDOW_MS = 60_000;

/** Reconnect delays for the live feed: 1 s, 2 s, 4 s … up to 15 s. */
const RECONNECT_MIN_MS = 1_000;
const RECONNECT_MAX_MS = 15_000;

/** The feed is quiet while the gateway is away, so the dashboard pings to prove the socket
 *  is alive. No message at all, pong included, for SILENCE_MS means it is dead. */
const PING_MS = 5_000;
const SILENCE_MS = 12_000;

export type LiveStatus = 'loading' | 'live' | 'stale' | 'error';

/** How data is currently arriving: pushed over the WebSocket, or polled over REST. */
export type LiveTransport = 'websocket' | 'polling';

export interface LiveFleetState {
  status: LiveStatus;
  transport: LiveTransport;
  view: FleetView | null;
  lastUpdated: Date | null;
  error: string | null;
  /** Outages, recoveries, buffering and security events, newest first. */
  activity: ActivityEvent[];
  refresh: () => void;
  /** Acknowledge every open fallback alert of one meter. Rejects if the API refuses. */
  acknowledgeFallbacks: (deviceId: string) => Promise<void>;
}

async function fetchSnapshot(signal: AbortSignal): Promise<FleetSnapshot> {
  const since = new Date(Date.now() - READINGS_WINDOW_MS).toISOString();
  const [devices, readings, uplinks, fallbacks] = await Promise.all([
    api.devices(signal),
    api.readings({ since, limit: 1000 }, signal),
    api.sessions({ active: true, participant: 'FASTAPI', limit: 5 }, signal),
    api.fallbackEvents({ acknowledged: false, limit: 200 }, signal),
  ]);
  return {
    devices,
    readings: readings.items,
    uplink: uplinks[0] ?? null,
    unacknowledgedFallbacks: fallbacks,
  };
}

/**
 * Merge a REST snapshot that raced a pushed batch: devices and readings stay live (with the
 * REST-only fields filled in), the rest comes from REST. Fallbacks pushed since the request
 * started (give or take a minute) are kept, since REST may not have seen them yet.
 */
function keepLive(
  live: FleetSnapshot,
  fresh: FleetSnapshot,
  requestedAt: string,
  acknowledged: ReadonlySet<string>,
): FleetSnapshot {
  const restDevices = new Map(fresh.devices.map((device) => [device.device_id, device]));
  const restFallbacks = new Set(fresh.unacknowledgedFallbacks.map((event) => event.event_id));
  const pushedFallbacks = live.unacknowledgedFallbacks.filter(
    // A minute of margin covers clock skew between browser and server.
    (event) =>
      !restFallbacks.has(event.event_id) &&
      !acknowledged.has(event.event_id) &&
      Date.parse(event.occurred_at) >= Date.parse(requestedAt) - 60_000,
  );
  return {
    devices: live.devices.map((device) => ({ ...restDevices.get(device.device_id), ...device })),
    readings: live.readings,
    uplink: live.uplink ?? fresh.uplink,
    unacknowledgedFallbacks: [...pushedFallbacks, ...fresh.unacknowledgedFallbacks],
  };
}

/**
 * Live fleet status for the dashboard.
 *
 * Loads a full snapshot over REST, then listens on WS /ws/dashboard and applies each pushed
 * message to it. If the socket drops, it reconnects with backoff and polls REST every
 * `pollMs` meanwhile, so the screen keeps moving either way. The last good data stays on
 * screen, marked stale, if both fail.
 */
export function useLiveFleet(pollMs: number = DEFAULT_POLL_MS): LiveFleetState {
  const [view, setView] = useState<FleetView | null>(null);
  const [status, setStatus] = useState<LiveStatus>('loading');
  const [transport, setTransport] = useState<LiveTransport>('polling');
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [activity, setActivity] = useState<ActivityEvent[]>([]);
  const kickRef = useRef<() => void>(() => {});
  const acknowledgeRef = useRef<(deviceId: string) => Promise<void>>(async () => {});

  useEffect(() => {
    let disposed = false;
    let snapshot: FleetSnapshot | null = null;
    let gatewayConnected: boolean | null = null; // null until the feed has told us

    let socket: WebSocket | null = null;
    let socketOpen = false;
    let reconnectDelay = RECONNECT_MIN_MS;
    let reconnectTimer: number | undefined;
    let silenceTimer: number | undefined;
    let pingTimer: number | undefined;

    let pollTimer: number | undefined;
    let controller: AbortController | null = null;

    let telemetryCount = 0; // pushed batches applied so far, to spot a resync racing one
    // Alerts acknowledged from this page. A REST read that started before the acknowledgement
    // can still list them as open, so they are filtered out of every snapshot shown.
    const acknowledged = new Set<string>();
    const withoutAcknowledged = (next: FleetSnapshot): FleetSnapshot =>
      next.unacknowledgedFallbacks.some((event) => acknowledged.has(event.event_id))
        ? {
            ...next,
            unacknowledgedFallbacks: next.unacknowledgedFallbacks.filter((event) => !acknowledged.has(event.event_id)),
          }
        : next;
    let events: ActivityEvent[] = [];
    let historyLoaded = false;
    let replay = IDLE_REPLAY;

    const addActivity = (incoming: ActivityEvent[]) => {
      const merged = mergeActivity(events, incoming);
      if (merged === events) return;
      events = merged;
      setActivity(merged);
    };

    // Recent history, once: uplink sessions, migrations and fallbacks from before the page opened.
    async function loadHistory() {
      try {
        // The fallback endpoint lists unacknowledged events first, so ask for each kind:
        // otherwise old open alerts would push newer acknowledged ones out of the page.
        const [uplinkSessions, migrations, openFallbacks, closedFallbacks] = await Promise.all([
          api.sessions({ participant: 'FASTAPI', limit: 10 }),
          api.migrationEvents({ limit: 20 }),
          api.fallbackEvents({ acknowledged: false, limit: 20 }),
          api.fallbackEvents({ acknowledged: true, limit: 20 }),
        ]);
        if (disposed) return;
        historyLoaded = true;
        addActivity(historyEvents({ uplinkSessions, migrations, fallbacks: [...openFallbacks, ...closedFallbacks] }));
      } catch {
        // Tried again after the next successful poll.
      }
    }

    /**
     * Put a snapshot on screen. `at` stamps the changes it brings: the server's send time for
     * pushed updates, the browser's clock for polled ones. `record: false` shows it without
     * adding events, for corrections that are not news.
     */
    const show = (incoming: FleetSnapshot, at: string = new Date().toISOString(), record = true) => {
      const next = withoutAcknowledged(incoming);
      if (snapshot && record) addActivity(snapshotEvents(snapshot, next, at));
      snapshot = next;
      setView(buildFleetView(next));
      setLastUpdated(new Date());
      setStatus('live');
      setError(null);
    };

    // ---- REST: first load, fallback polling, periodic resync ----------------------------

    const schedulePoll = (delay: number) => {
      window.clearTimeout(pollTimer);
      if (!disposed) pollTimer = window.setTimeout(poll, delay);
    };

    async function poll() {
      if (document.hidden && !socketOpen) return; // resumed by the visibilitychange listener
      controller?.abort();
      controller = new AbortController();
      const pushesBefore = telemetryCount;
      const startedAt = new Date().toISOString();
      try {
        let fresh = await fetchSnapshot(controller.signal);
        if (disposed) return;
        // The feed knows better than the sessions table whether the gateway is still there.
        if (gatewayConnected === false) fresh = { ...fresh, uplink: null };
        // A batch pushed while the requests were out is newer than what REST read. Keep the
        // live devices and readings, so a resync never rolls the fleet back for a moment.
        if (snapshot && telemetryCount !== pushesBefore) fresh = keepLive(snapshot, fresh, startedAt, acknowledged);
        show(fresh);
        if (!historyLoaded) void loadHistory();
      } catch (caught) {
        if (disposed || (caught instanceof DOMException && caught.name === 'AbortError')) return;
        if (!socketOpen) {
          setError(caught instanceof Error ? caught.message : 'Unable to load live data');
          setStatus((previous) => (previous === 'live' || previous === 'stale' ? 'stale' : 'error'));
        }
      }
      schedulePoll(socketOpen ? RESYNC_MS : pollMs);
    }

    // ---- WebSocket live feed ------------------------------------------------------------

    const resetSilenceTimer = () => {
      window.clearTimeout(silenceTimer);
      silenceTimer = window.setTimeout(() => socket?.close(4000, 'no messages'), SILENCE_MS);
    };

    function connect() {
      if (disposed) return;
      const ws = new WebSocket(DASHBOARD_WS_URL);
      socket = ws;

      ws.onopen = () => {
        if (socket !== ws) return;
        socketOpen = true;
        reconnectDelay = RECONNECT_MIN_MS;
        setTransport('websocket');
        resetSilenceTimer();
        window.clearInterval(pingTimer);
        pingTimer = window.setInterval(() => ws.send('{"type":"ping"}'), PING_MS);
        schedulePoll(0); // fill whatever happened while the feed was down
      };

      ws.onmessage = (event) => {
        if (socket !== ws) return;
        resetSilenceTimer();
        const message = parseLiveMessage(event.data);
        if (!message) return;
        if (message.type === 'welcome' || message.type === 'gateway_status') {
          gatewayConnected = (message.type === 'welcome' ? message.payload.gateway : message.payload).connected;
        }
        if (message.type === 'error') {
          console.warn('dashboard feed rejected a message:', message.payload);
          return;
        }
        const live = messageEvents(message, replay);
        replay = live.replay;
        addActivity(live.events);
        if (!snapshot) return; // the REST snapshot that follows onopen covers it
        if (message.type === 'telemetry') telemetryCount += 1;
        const result = applyLiveMessage(snapshot, message, READINGS_WINDOW_MS);
        // welcome only corrects what REST said on load or reconnect (a dead gateway's session
        // row that was never closed); the outage it reveals is not happening now.
        if (result.snapshot !== snapshot) show(result.snapshot, message.timestamp, message.type !== 'welcome');
        if (result.resync) schedulePoll(0);
      };

      ws.onclose = () => {
        if (socket !== ws) return;
        socket = null;
        window.clearTimeout(silenceTimer);
        window.clearInterval(pingTimer);
        if (disposed) return;
        if (socketOpen) {
          socketOpen = false;
          gatewayConnected = null;
          replay = IDLE_REPLAY; // a replay cut short cannot report its end
          schedulePoll(0); // fall back to polling straight away
        }
        setTransport('polling');
        reconnectTimer = window.setTimeout(connect, reconnectDelay);
        reconnectDelay = Math.min(reconnectDelay * 2, RECONNECT_MAX_MS);
      };
      // onerror is always followed by onclose, which handles it.
    }

    const onVisibility = () => {
      if (!document.hidden) schedulePoll(0);
    };

    kickRef.current = () => {
      schedulePoll(0);
      if (!socket) {
        window.clearTimeout(reconnectTimer);
        reconnectDelay = RECONNECT_MIN_MS;
        connect();
      }
    };
    acknowledgeRef.current = async (deviceId) => {
      const open = snapshot?.unacknowledgedFallbacks.filter((event) => event.device_id === deviceId) ?? [];
      try {
        // One request per alert; stop at the first refusal so the error names what failed.
        for (const event of open) {
          await api.acknowledgeFallback(event.event_id);
          acknowledged.add(event.event_id);
        }
      } finally {
        // Not news, so no activity row: the alerts that were acknowledged leave the screen.
        if (!disposed && snapshot && open.length) show(snapshot, undefined, false);
      }
    };
    document.addEventListener('visibilitychange', onVisibility);
    schedulePoll(0);
    connect();

    return () => {
      disposed = true;
      window.clearTimeout(pollTimer);
      window.clearTimeout(reconnectTimer);
      window.clearTimeout(silenceTimer);
      window.clearInterval(pingTimer);
      controller?.abort();
      document.removeEventListener('visibilitychange', onVisibility);
      const ws = socket;
      socket = null;
      ws?.close(1000, 'dashboard closed');
    };
  }, [pollMs]);

  const refresh = useCallback(() => kickRef.current(), []);
  const acknowledgeFallbacks = useCallback((deviceId: string) => acknowledgeRef.current(deviceId), []);

  return { status, transport, view, lastUpdated, error, activity, refresh, acknowledgeFallbacks };
}
