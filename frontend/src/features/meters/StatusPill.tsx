import type { MeterStatus } from '../../types';

interface StatusPillProps {
  status: MeterStatus;
}

const STATUS_CLASS: Record<MeterStatus, string> = {
  'Protected':    'pill pill--protected',
  'Fallback':     'pill pill--fallback',
  'Downgrade':    'pill pill--downgrade',
  'Offline':      'pill pill--offline',
  'Migrating':    'pill pill--migrating',
  'Not migrated': 'pill pill--not-migrated',
};

export function StatusPill({ status }: StatusPillProps) {
  return <span className={STATUS_CLASS[status]}>{status}</span>;
}