import type { DeviceDto, FallbackEventDto, MigrationEventDto, ReadingsPageDto, SessionDto } from './types';

export const API_BASE_URL: string =
  (import.meta.env.VITE_API_BASE_URL as string | undefined)?.replace(/\/+$/, '')
  || 'http://localhost:8000';

/** The dashboard live feed, on the same host as the REST API. */
export const DASHBOARD_WS_URL: string = `${API_BASE_URL.replace(/^http/, 'ws')}/ws/dashboard`;

export class ApiError extends Error {
  readonly status: number;

  constructor(path: string, status: number) {
    super(`GET ${path} failed with HTTP ${status}`);
    this.name = 'ApiError';
    this.status = status;
  }
}

async function getJson<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    headers: { Accept: 'application/json' },
    signal,
  });
  if (!response.ok) {
    throw new ApiError(path, response.status);
  }
  return (await response.json()) as T;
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
};
