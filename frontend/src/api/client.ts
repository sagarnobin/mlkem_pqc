import type { DeviceDto, FallbackEventDto, MigrationEventDto, ReadingsPageDto, SessionDto } from './types';

export const API_BASE_URL: string =
  (import.meta.env.VITE_API_BASE_URL as string | undefined)?.replace(/\/+$/, '')
  || 'http://localhost:8000';

/** The dashboard live feed, on the same host as the REST API. */
export const DASHBOARD_WS_URL: string = `${API_BASE_URL.replace(/^http/, 'ws')}/ws/dashboard`;

export class ApiError extends Error {
  readonly status: number;
  /** The API's own explanation (FastAPI's `detail`), when it sent one. */
  readonly detail: string | null;

  constructor(method: string, path: string, status: number, detail: string | null = null) {
    super(detail ?? `${method} ${path} failed with HTTP ${status}`);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
  }
}

async function errorDetail(response: Response): Promise<string | null> {
  try {
    const body = (await response.json()) as { detail?: unknown };
    return typeof body.detail === 'string' ? body.detail : null;
  } catch {
    return null;
  }
}

async function getJson<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    headers: { Accept: 'application/json' },
    signal,
  });
  if (!response.ok) {
    throw new ApiError('GET', path, response.status, await errorDetail(response));
  }
  return (await response.json()) as T;
}

async function sendJson<T>(method: 'POST' | 'PATCH', path: string): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    method,
    headers: { Accept: 'application/json' },
  });
  if (!response.ok) {
    throw new ApiError(method, path, response.status, await errorDetail(response));
  }
  return (await response.json()) as T;
}

const postJson = <T>(path: string) => sendJson<T>('POST', path);

/** What the API answers when it has passed a command on to the gateway (HTTP 202). */
export interface CommandAcceptedDto {
  [key: string]: unknown;
}

function query(params: Record<string, string | number | boolean | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined) search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : '';
}

export interface HealthDto {
  status: string;
  env?: string;
}

export const api = {
  health: (signal?: AbortSignal) => getJson<HealthDto>('/health', signal),

  devices: (signal?: AbortSignal) => getJson<DeviceDto[]>('/devices', signal),

  readings: (
    params: { since?: string; sensor_id?: string; limit?: number },
    signal?: AbortSignal,
  ) => getJson<ReadingsPageDto>(`/readings${query(params)}`, signal),

  sessions: (
    params: { active?: boolean; participant?: string; limit?: number },
    signal?: AbortSignal,
  ) => getJson<SessionDto[]>(`/sessions${query(params)}`, signal),

  migrationEvents: (params: { limit?: number }, signal?: AbortSignal) =>
    getJson<MigrationEventDto[]>(`/migration-events${query(params)}`, signal),

  fallbackEvents: (
    params: { acknowledged?: boolean; limit?: number },
    signal?: AbortSignal,
  ) => getJson<FallbackEventDto[]>(`/fallback-events${query(params)}`, signal),

  /** Ask a meter to move one step: classical → hybrid → pure ML-KEM. */
  migrate: (deviceId: string) =>
    postJson<CommandAcceptedDto>(`/devices/${encodeURIComponent(deviceId)}/migrate`),

  /**
   * Renew session keys now instead of waiting for the hourly timer: every connected meter's
   * session with the gateway, and the gateway's own session with the API.
   */
  renewKeys: () => postJson<CommandAcceptedDto>('/gateway/renew-keys'),

  /** Mark a fallback alert as seen. Safe to call twice. */
  acknowledgeFallback: (eventId: string) =>
    sendJson<FallbackEventDto>('PATCH', `/fallback-events/${encodeURIComponent(eventId)}/acknowledge`),

  /** Force a meter back to classical. */
  rollback: (deviceId: string) =>
    postJson<CommandAcceptedDto>(`/devices/${encodeURIComponent(deviceId)}/rollback`),
};
