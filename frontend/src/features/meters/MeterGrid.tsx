import { useEffect, useState } from 'react';
import type { MeterAction, MeterData } from '../../types';
import { MeterCard } from './MeterCard';

interface MeterGridProps {
  meters: MeterData[];
  emptyMessage?: string;
  onAction?: (meterId: string, action: MeterAction) => Promise<void>;
  onAcknowledge?: (meterId: string) => Promise<void>;
  /** Asks every connected meter, and the gateway's link to the API, to renew session keys now. */
  onRenewKeys?: () => Promise<void>;
}

type RenewState = { kind: 'idle' } | { kind: 'sending' } | { kind: 'sent' } | { kind: 'failed'; message: string };

export function MeterGrid({
  meters,
  emptyMessage = 'No meters registered yet.',
  onAction,
  onAcknowledge,
  onRenewKeys,
}: MeterGridProps) {
  const [renew, setRenew] = useState<RenewState>({ kind: 'idle' });

  // The confirmation fades after a while; the cards' renewal timers show the result anyway.
  useEffect(() => {
    if (renew.kind !== 'sent') return;
    const timer = window.setTimeout(() => setRenew({ kind: 'idle' }), 8_000);
    return () => window.clearTimeout(timer);
  }, [renew.kind]);

  async function renewKeys() {
    if (!onRenewKeys) return;
    setRenew({ kind: 'sending' });
    try {
      await onRenewKeys();
      setRenew({ kind: 'sent' });
    } catch (caught) {
      setRenew({
        kind: 'failed',
        message: caught instanceof Error ? caught.message : 'The renewal could not be requested',
      });
    }
  }

  const online = meters.filter((meter) => meter.status !== 'Offline').length;

  return (
    <section className="section">
      <div className="section__header section__header--with-action">
        <div>
          <h2 className="section__title">Every meter</h2>
          <p className="section__subtitle">
            Readings, recent trends, encryption mode on each hop, and recommended next steps.
            Each meter is represented individually.
          </p>
        </div>
        {onRenewKeys && meters.length > 0 && (
          <div className="meter-grid__renew">
            <button
              type="button"
              className="meter-btn meter-btn--ghost meter-grid__renew-btn"
              disabled={renew.kind === 'sending' || online === 0}
              aria-busy={renew.kind === 'sending'}
              onClick={() => void renewKeys()}
            >
              {renew.kind === 'sending' ? 'Requesting…' : 'Renew keys now'}
            </button>
            <span
              className={`meter-grid__renew-note${renew.kind === 'failed' ? ' meter-grid__renew-note--error' : ''}`}
              role={renew.kind === 'failed' ? 'alert' : 'status'}
            >
              {renew.kind === 'sent' && `Sent: ${online} connected meter${online === 1 ? '' : 's'} and the gateway will renew within seconds`}
              {renew.kind === 'failed' && renew.message}
              {(renew.kind === 'idle' || renew.kind === 'sending') && 'Fresh key exchange on every meter session and the gateway link, instead of waiting for the hourly timer'}
            </span>
          </div>
        )}
      </div>
      {meters.length === 0 ? (
        <p className="meter-grid__empty">{emptyMessage}</p>
      ) : (
        <div className="meter-grid">
          {meters.map((meter) => (
            <MeterCard key={meter.id} meter={meter} onAction={onAction} onAcknowledge={onAcknowledge} />
          ))}
        </div>
      )}
    </section>
  );
}
