import type { MeterData, MeterStatus } from '../../types';
import { Sparkline } from './Sparkline';
import { ModeChip } from './ModeChip';
import { StatusPill } from './StatusPill';

interface MeterCardProps {
  meter: MeterData;
}

// Pick sparkline colour by status
const SPARK_COLOR: Record<MeterStatus, string> = {
  'Protected':    '#4ade80',
  'Fallback':     '#facc15',
  'Downgrade':    '#f87171',
  'Offline':      '#6b7280',
  'Migrating':    '#60a5fa',
  'Not migrated': '#94a3b8',
};

// Action button variant
const ACTION_CLASS: Record<string, string> = {
  'Roll back':          'meter-btn meter-btn--ghost',
  'Migrate to ML-KEM':  'meter-btn meter-btn--primary',
  'Migrate to hybrid':  'meter-btn meter-btn--primary',
  'Waiting for link':   'meter-btn meter-btn--disabled',
  'Migration running':  'meter-btn meter-btn--muted',
};

export function MeterCard({ meter }: MeterCardProps) {
  const sparkColor = SPARK_COLOR[meter.status];
  const hasReading = meter.status !== 'Offline' && meter.watts !== null;

  return (
    <article className={`meter-card meter-card--${meter.status.toLowerCase().replace(' ', '-')}`}>

      {/* ── Header ── */}
      <div className="meter-card__header">
        <span className="meter-card__id">{meter.id}</span>
        <StatusPill status={meter.status} />
      </div>

      {/* ── Watt reading ── */}
      <div className="meter-card__reading">
        <span className="meter-card__watts">
          {hasReading ? meter.watts!.toFixed(1) : '—'}
          {hasReading && <span className="meter-card__unit"> W</span>}
        </span>
        <span className="meter-card__time">{meter.lastSeen}</span>
      </div>

      {/* ── Sparkline ── */}
      <div className="meter-card__sparkline">
        <span className="meter-card__spark-label">15 s ago</span>
        <Sparkline data={meter.sparkline} color={sparkColor} width={120} height={28} />
        <span className="meter-card__spark-label">now</span>
      </div>

      {/* ── Hop modes ── */}
      <div className="meter-card__hops">
        <div className="meter-card__hop">
          <span className="meter-card__hop-label">To gateway</span>
          <ModeChip mode={meter.toGateway} />
        </div>
        <div className="meter-card__hop">
          <span className="meter-card__hop-label">To cloud</span>
          <ModeChip mode={meter.toCloud} />
        </div>
      </div>

      {/* ── Protection status line ── */}
      <div className="meter-card__protection">
        {meter.protectedEndToEnd ? (
          <span className="meter-card__e2e meter-card__e2e--ok">
            <span className="meter-card__e2e-icon">✓</span> Protected end to end
          </span>
        ) : (
          <span className="meter-card__e2e meter-card__e2e--warn">
            <span className="meter-card__e2e-icon">⚠</span> {meter.exposureNote ?? 'Exposed'}
          </span>
        )}
      </div>

      {/* ── Extra note (fallback reason / offline / migration) ── */}
      {(meter.offlineNote || meter.migrationNote) && (
        <p className="meter-card__note">
          {meter.offlineNote ?? meter.migrationNote}
        </p>
      )}

      {/* ── Firmware / renewal / buffer ── */}
      <div className="meter-card__meta">
        <span>Firmware {meter.firmware}</span>
        <span>Renewal {meter.renewalIn}</span>
        <span>Buffer {meter.bufferHeld} held</span>
      </div>

      {/* ── Action button ── */}
      {meter.action && (
        <button
          className={ACTION_CLASS[meter.action] ?? 'meter-btn meter-btn--primary'}
          disabled={meter.action === 'Waiting for link' || meter.action === 'Migration running'}
        >
          {meter.action}
        </button>
      )}

    </article>
  );
}