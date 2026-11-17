import { useEffect, useState } from 'react';
import type { MeterAction, MeterData, MeterStatus } from '../../types';
import { Sparkline } from './Sparkline';
import { ModeChip } from './ModeChip';
import { StatusPill } from './StatusPill';

interface MeterCardProps {
  meter: MeterData;
  /** Sends the card's action to the API. Rejects with a message the card shows. */
  onAction?: (meterId: string, action: MeterAction) => Promise<void>;
  /** Acknowledges the meter's open fallback alerts. Rejects with a message the card shows. */
  onAcknowledge?: (meterId: string) => Promise<void>;
}

/** Actions that send a command; the others only describe what is happening. */
const COMMANDS: ReadonlySet<MeterAction> = new Set(['Migrate to hybrid', 'Migrate to ML-KEM', 'Roll back']);

/** Give up waiting for the live feed to show the change after this long. */
const SEND_TIMEOUT_MS = 15_000;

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

export function MeterCard({ meter, onAction, onAcknowledge }: MeterCardProps) {
  const sparkColor = SPARK_COLOR[meter.status];
  const hasReading = meter.status !== 'Offline' && meter.watts !== null;
  // The command in flight, and the meter's state when it was sent. The buttons stay busy
  // until the live feed shows the meter changing (status or mode), or the wait times out.
  const stateKey = `${meter.status}|${meter.toGateway}`;
  const [pending, setPending] = useState<{ action: MeterAction; from: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Rolling back lowers security, so it takes a second click to confirm.
  const [confirmRollBack, setConfirmRollBack] = useState(false);
  const sending = pending !== null && pending.from === stateKey;

  useEffect(() => {
    if (!sending) return;
    const timer = window.setTimeout(() => setPending(null), SEND_TIMEOUT_MS);
    return () => window.clearTimeout(timer);
  }, [sending]);

  useEffect(() => {
    if (!confirmRollBack) return;
    const timer = window.setTimeout(() => setConfirmRollBack(false), 4_000);
    return () => window.clearTimeout(timer);
  }, [confirmRollBack]);

  const isCommand = meter.action !== null && COMMANDS.has(meter.action);

  async function run(action: MeterAction) {
    if (!onAction) return;
    setError(null);
    setConfirmRollBack(false);
    setPending({ action, from: stateKey });
    try {
      await onAction(meter.id, action);
    } catch (caught) {
      setPending(null);
      setError(caught instanceof Error ? caught.message : 'The command could not be sent');
    }
  }

  function rollBack() {
    if (confirmRollBack) void run('Roll back');
    else setConfirmRollBack(true);
  }

  const [acknowledging, setAcknowledging] = useState(false);

  async function acknowledge() {
    if (!onAcknowledge) return;
    setError(null);
    setAcknowledging(true);
    try {
      await onAcknowledge(meter.id);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'The alert could not be acknowledged');
    } finally {
      setAcknowledging(false);
    }
  }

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
          type="button"
          className={ACTION_CLASS[meter.action] ?? 'meter-btn meter-btn--primary'}
          disabled={!isCommand || !onAction || sending}
          aria-busy={sending && pending?.action === meter.action}
          onClick={() => meter.action && void run(meter.action)}
        >
          {sending && pending?.action === meter.action ? 'Sending…' : meter.action}
        </button>
      )}
      {meter.status === 'Fallback' && onAcknowledge && (
        <button
          type="button"
          className="meter-btn meter-btn--ghost"
          disabled={acknowledging}
          aria-busy={acknowledging}
          onClick={() => void acknowledge()}
        >
          {acknowledging ? 'Acknowledging…' : 'Acknowledge fallback alert'}
        </button>
      )}
      {meter.canRollBack && onAction && (
        <button
          type="button"
          className={`meter-btn ${confirmRollBack ? 'meter-btn--danger' : 'meter-btn--ghost'}`}
          disabled={sending}
          aria-busy={sending && pending?.action === 'Roll back'}
          onClick={rollBack}
        >
          {sending && pending?.action === 'Roll back'
            ? 'Sending…'
            : confirmRollBack
              ? 'Click again to roll back to Classical'
              : 'Roll back to Classical'}
        </button>
      )}
      {error && (
        <p className="meter-card__action-error" role="alert">
          {error}
        </p>
      )}

    </article>
  );
}