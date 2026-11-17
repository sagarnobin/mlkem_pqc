import type { FleetSummary as FleetSummaryData } from './mapFleet';
import { ModeChip } from '../meters/ModeChip';

interface FleetSummaryProps {
  summary: FleetSummaryData;
}

interface StatProps {
  label: string;
  value: string | number;
  tone?: 'ok' | 'warn' | 'bad' | 'muted';
  detail?: string;
}

function Stat({ label, value, tone, detail }: StatProps) {
  return (
    <div className={`fleet-stat${tone ? ` fleet-stat--${tone}` : ''}`}>
      <span className="fleet-stat__label">{label}</span>
      <span className="fleet-stat__value">{value}</span>
      {detail && <span className="fleet-stat__detail">{detail}</span>}
    </div>
  );
}

export function FleetSummary({ summary }: FleetSummaryProps) {
  const { modes, total } = summary;
  const pct = (n: number) => (total ? `${(n / total) * 100}%` : '0%');

  return (
    <section className="section" aria-labelledby="fleet-title">
      <div className="section__header">
        <h2 className="section__title" id="fleet-title">Fleet status</h2>
        <p className="section__subtitle">
          Connection state and encryption mode of every meter, refreshed from the API.
        </p>
      </div>

      <div className="fleet-stats">
        <Stat
          label="Online"
          value={`${summary.online} / ${total}`}
          tone={summary.offline ? 'warn' : 'ok'}
          detail={summary.offline ? `${summary.offline} offline` : 'All meters reporting'}
        />
        <Stat
          label="Protected end to end"
          value={summary.protectedEndToEnd}
          tone={summary.protectedEndToEnd === total && total > 0 ? 'ok' : 'muted'}
          detail={`of ${total} meters`}
        />
        <Stat
          label="Open fallback alerts"
          value={summary.openFallbacks}
          tone={summary.openFallbacks ? 'bad' : 'ok'}
          detail={summary.openFallbacks ? 'Unacknowledged' : 'None'}
        />
        <Stat
          label="Buffered readings"
          value={summary.bufferHeld}
          tone={summary.bufferHeld ? 'warn' : 'muted'}
          detail={summary.migrating ? `${summary.migrating} migrating` : 'Held on meters'}
        />
        <div className="fleet-stat">
          <span className="fleet-stat__label">Gateway uplink</span>
          <span className="fleet-stat__value fleet-stat__value--chip">
            <ModeChip mode={summary.uplinkMode} />
          </span>
          <span className="fleet-stat__detail">
            {summary.uplinkMode ? 'Gateway ↔ API session' : 'Gateway not connected'}
          </span>
        </div>
      </div>

      <div className="fleet-migration" aria-label="Migration progress, meter to gateway">
        <div className="fleet-migration__bar" role="img"
          aria-label={`ML-KEM ${modes['ML-KEM']}, Hybrid ${modes.Hybrid}, Classical ${modes.Classical}`}>
          <span className="fleet-migration__seg fleet-migration__seg--mlkem" style={{ width: pct(modes['ML-KEM']) }} />
          <span className="fleet-migration__seg fleet-migration__seg--hybrid" style={{ width: pct(modes.Hybrid) }} />
          <span className="fleet-migration__seg fleet-migration__seg--classical" style={{ width: pct(modes.Classical) }} />
        </div>
        <div className="fleet-migration__legend">
          <span><i className="fleet-migration__key fleet-migration__key--mlkem" />ML-KEM {modes['ML-KEM']}</span>
          <span><i className="fleet-migration__key fleet-migration__key--hybrid" />Hybrid {modes.Hybrid}</span>
          <span><i className="fleet-migration__key fleet-migration__key--classical" />Classical {modes.Classical}</span>
        </div>
      </div>
    </section>
  );
}
