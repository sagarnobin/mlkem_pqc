import { useCallback, useEffect, useState } from 'react';
import { api } from '../api/client';

export type BackendStatus = 'checking' | 'online' | 'offline';

const HEALTH_POLL_MS = 30_000;

export function useBackendHealth() {
  const [status, setStatus] = useState<BackendStatus>('checking');
  const [environment, setEnvironment] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const check = useCallback(async () => {
    setStatus('checking');
    setError(null);
    try {
      const payload = await api.health();
      if (payload?.status !== 'ok') {
        throw new Error('The backend returned an unexpected health response');
      }
      setStatus('online');
      setEnvironment(typeof payload.env === 'string' ? payload.env : 'unknown');
    } catch (caught) {
      setStatus('offline');
      setEnvironment(null);
      setError(caught instanceof Error ? caught.message : 'Unable to reach the backend');
    }
  }, []);

  useEffect(() => {
    const initialId = window.setTimeout(() => void check(), 0);
    const intervalId = window.setInterval(() => void check(), HEALTH_POLL_MS);
    return () => {
      window.clearTimeout(initialId);
      window.clearInterval(intervalId);
    };
  }, [check]);

  return { status, environment, error, check };
}
