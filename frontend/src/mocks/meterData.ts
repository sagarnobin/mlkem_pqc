import type { MeterAction, MeterData, MeterStatus, EncryptionMode } from '../types';

interface MeterProfile {
  status: MeterStatus;
  toGateway: EncryptionMode;
  toCloud: EncryptionMode;
  watts: number | null;
  action: MeterAction | null;
  exposureNote?: string;
  migrationNote?: string;
  offlineNote?: string;
}

const meterProfiles: MeterProfile[] = [
  { status: 'Protected', toGateway: 'ML-KEM', toCloud: 'ML-KEM', watts: 842.6, action: null },
  { status: 'Protected', toGateway: 'ML-KEM', toCloud: 'Hybrid', watts: 516.3, action: null },
  { status: 'Protected', toGateway: 'Hybrid', toCloud: 'ML-KEM', watts: 1204.8, action: null },
  { status: 'Protected', toGateway: 'ML-KEM', toCloud: 'ML-KEM', watts: 391.2, action: null },
  { status: 'Protected', toGateway: 'Hybrid', toCloud: 'Hybrid', watts: 672.1, action: null },
  {
    status: 'Fallback',
    toGateway: 'Hybrid',
    toCloud: 'ML-KEM',
    watts: 728.4,
    action: 'Migrate to ML-KEM',
    exposureNote: 'Fallback active on meter-to-gateway hop',
  },
  {
    status: 'Fallback',
    toGateway: 'Classical',
    toCloud: 'Hybrid',
    watts: 483.7,
    action: 'Migrate to hybrid',
    exposureNote: 'Fallback active on meter-to-gateway hop',
  },
  {
    status: 'Fallback',
    toGateway: 'Hybrid',
    toCloud: 'Hybrid',
    watts: 956.2,
    action: 'Migrate to ML-KEM',
    exposureNote: 'Fallback active on meter-to-gateway hop',
  },
  {
    status: 'Downgrade',
    toGateway: 'Classical',
    toCloud: 'ML-KEM',
    watts: 1104.5,
    action: 'Roll back',
    exposureNote: 'Classical encryption detected',
  },
  {
    status: 'Downgrade',
    toGateway: 'ML-KEM',
    toCloud: 'Classical',
    watts: 624.8,
    action: 'Roll back',
    exposureNote: 'Classical encryption detected',
  },
  {
    status: 'Offline',
    toGateway: 'ML-KEM',
    toCloud: 'ML-KEM',
    watts: null,
    action: 'Waiting for link',
    offlineNote: 'No recent readings received.',
  },
  {
    status: 'Migrating',
    toGateway: 'Hybrid',
    toCloud: 'Hybrid',
    watts: 391.2,
    action: 'Migration running',
    migrationNote: 'Credential rotation is underway.',
  },
  {
    status: 'Not migrated',
    toGateway: 'Classical',
    toCloud: 'Classical',
    watts: 672.1,
    action: 'Migrate to hybrid',
    exposureNote: 'Classical encryption on both hops',
  },
  {
    status: 'Not migrated',
    toGateway: 'Classical',
    toCloud: 'Hybrid',
    watts: 539.6,
    action: 'Migrate to ML-KEM',
    exposureNote: 'Meter connection is not yet migrated',
  },
  {
    status: 'Not migrated',
    toGateway: 'Hybrid',
    toCloud: 'Classical',
    watts: 915.3,
    action: 'Migrate to ML-KEM',
    exposureNote: 'Cloud connection is not yet migrated',
  },
];

function createSampleMeter(profile: MeterProfile, index: number): MeterData {
  const sparkline = Array.from({ length: 15 }, (_, point) =>
    Math.round(40 + Math.sin((point + index) * 0.8) * 12 + index * 1.5),
  );

  return {
    id: `METER-${String(index + 1).padStart(3, '0')}`,
    ...profile,
    lastSeen: profile.status === 'Offline' ? 'No signal' : 'Sample',
    sparkline,
    protectedEndToEnd: profile.status === 'Protected',
    firmware: '1.4.2',
    renewalIn: '—',
    bufferHeld: 0,
  };
}

export const sampleMeters: MeterData[] = meterProfiles.map(createSampleMeter);
