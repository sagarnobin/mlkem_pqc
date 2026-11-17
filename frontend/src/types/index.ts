// ─── Encryption modes ────────────────────────────────────────────────────────
export type EncryptionMode = 'ML-KEM' | 'Hybrid' | 'Classical';

// ─── Meter status ─────────────────────────────────────────────────────────────
export type MeterStatus =
  | 'Protected'
  | 'Fallback'
  | 'Downgrade'
  | 'Offline'
  | 'Migrating'
  | 'Not migrated';

// ─── Single meter data ────────────────────────────────────────────────────────
export interface MeterData {
  id: string;                        // e.g. "METER-001"
  status: MeterStatus;
  watts: number | null;              // null when offline
  lastSeen: string;                  // e.g. "14:21:07"
  sparkline: number[];               // 15 data points
  toGateway: EncryptionMode;
  toCloud: EncryptionMode | null;    // null when the gateway uplink is down
  protectedEndToEnd: boolean;
  exposureNote?: string;             // shown when not protected
  firmware: string;                  // e.g. "1.4.2"
  renewalIn: string;                 // e.g. "in 12 min" | "paused"
  bufferHeld: number;                // number of readings
  action: MeterAction | null;
  canRollBack?: boolean;             // online, settled and above classical
  migrationNote?: string;            // extra line for Migrating status
  offlineNote?: string;              // extra line for Offline status
}

export type MeterAction =
  | 'Roll back'
  | 'Migrate to ML-KEM'
  | 'Migrate to hybrid'
  | 'Waiting for link'
  | 'Migration running';

// ─── System map link ──────────────────────────────────────────────────────────
export interface SystemLink {
  label: string;
  detail: string;
  mode: EncryptionMode | 'Mixed' | 'TLS' | 'External';
  direction: 'forward' | 'reverse' | 'bidirectional';
}