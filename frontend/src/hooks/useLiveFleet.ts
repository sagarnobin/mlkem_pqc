import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../api/client';
import { buildFleetView, type FleetSnapshot, type FleetView } from '../features/fleet/mapFleet';

/** The gateway sends one batch per second; polling every 2 s keeps the view current. */
export const DEFAULT_POLL_MS = 2_000;

/** How far back to fetch readings for the sparklines. Generous to absorb small clock skew. */
const READINGS_WINDOW_MS = 60_000;

export type LiveStatus = 'loading' | 'live' | 'stale' | 'error';

export interface LiveFleetState {
  status: LiveStatus;
  view: FleetView | null;
  lastUpdated: Date | null;
  error: string | null;
  refresh: () => void;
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
 * Polls the REST API for fleet status, recent readings, the gateway uplink and open fallbacks.
 * Requests never overlap, polling pauses while the tab is hidden, and the last good data stays
 * on screen (marked stale) if a poll fails.
 *
 * When the backend gains a dashboard WebSocket (SCRUM-40), this hook is the one place to swap.
 */
export function useLiveFleet(pollMs: number = DEFAULT_POLL_MS): LiveFleetState {
  const [view, setView] = useState<FleetView | null>(null);
  const [status, setStatus] = useState<LiveStatus>('loading');
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);
  const [error, setError] = useState<string | null>(null);
  const kickRef = useRef<() => void>(() => {});

  useEffect(() => {
    let timer: number | undefined;
    let controller: AbortController | null = null;
    let disposed = false;

    const schedule = (delay: number) => {
      window.clearTimeout(timer);
      if (!disposed) timer = window.setTimeout(tick, delay);
    };

    async function tick() {
      if (document.hidden) return; // resumed by the visibilitychange listener
      controller?.abort();
      controller = new AbortController();
      try {
        const snapshot = await fetchSnapshot(controller.signal);
        if (disposed) return;
        setView(buildFleetView(snapshot));
        setLastUpdated(new Date());
        setStatus('live');
        setError(null);
      } catch (caught) {
        if (disposed || (caught instanceof DOMException && caught.name === 'AbortError')) return;
        setError(caught instanceof Error ? caught.message : 'Unable to load live data');
        setStatus((previous) => (previous === 'live' || previous === 'stale' ? 'stale' : 'error'));
      }
      schedule(pollMs);
    }

    const onVisibility = () => {
      if (!document.hidden) schedule(0);
    };

    kickRef.current = () => schedule(0);
    document.addEventListener('visibilitychange', onVisibility);
    schedule(0);

    return () => {
      disposed = true;
      window.clearTimeout(timer);
      controller?.abort();
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [pollMs]);

  const refresh = useCallback(() => kickRef.current(), []);

  return { status, view, lastUpdated, error, refresh };
}
