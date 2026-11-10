import type { SystemLink } from '../types';

export const systemLinks: readonly [SystemLink, SystemLink, SystemLink, SystemLink] = [
  {
    label: 'Meter ↔ gateway',
    detail: 'Telemetry and control messages',
    mode: 'Mixed',
    direction: 'bidirectional',
  },
  {
    label: 'Gateway ↔ API',
    detail: 'Application data and commands',
    mode: 'Hybrid',
    direction: 'bidirectional',
  },
  {
    label: 'API ↔ database',
    detail: 'Data reads and writes',
    mode: 'TLS',
    direction: 'bidirectional',
  },
  {
    label: 'Dashboard ↔ API',
    detail: 'Live data and user actions',
    mode: 'External',
    direction: 'bidirectional',
  },
];
