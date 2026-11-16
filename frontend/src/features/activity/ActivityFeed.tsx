import type { FleetView } from '../fleet/mapFleet';
import type { ActivityEvent, ActivityKind } from './activity';

interface ActivityFeedProps {
  view: FleetView;
  events: ActivityEvent[];
}

const KIND_LABEL: Record<ActivityKind, string> = {
  outage: 'Outage',
  recovery: 'Recovered',
  buffer: 'Buffer',
  migration: 'Migration',
  fallback: 'Fallback',
};

function formatTime(iso: string): string {
  const date = new Date(iso);
  const time = date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
  return date.toDateString() === new Date().toDateString()
    ? time
    : `${date.toLocaleDateString([], { day: 'numeric', month: 'short' })} ${time}`;
}

interface Ongoing {
  key: string;
  tone: 'alert' | 'warn';
  text: string;
}

/** What is wrong right now, from the current fleet view. */
function ongoingProblems(view: FleetView): Ongoing[] {
  const problems: Ongoing[] = [];
  if (view.summary.uplinkMode === null) {
    problems.push({
      key: 'uplink',
      tone: 'alert',
      text: 'Gateway uplink down: meter data is held at the gateway until it reconnects',
    });
  }
  // With the uplink down, every meter goes quiet after 30 s although it is fine: its data is
  // held at the gateway. Only call meters offline while the uplink is up.
  const offline = view.summary.uplinkMode === null
    ? []
    : view.meters.filter((meter) => meter.status === 'Offline').map((meter) => meter.id);
  if (offline.length) {
    problems.push({
      key: 'offline',
      tone: 'alert',
      text: `${offline.length} meter${offline.length === 1 ? '' : 's'} offline: ${offline.join(', ')}`,
    });
  }
  const buffering = view.meters.filter((meter) => meter.bufferHeld > 0);
  if (buffering.length) {
    problems.push({
      key: 'buffer',
      tone: 'warn',
      text: `${view.summary.bufferHeld} reading${view.summary.bufferHeld === 1 ? '' : 's'} buffered on ${buffering.map((meter) => meter.id).join(', ')}`,
    });
  }
  return problems;
}

export function ActivityFeed({ view, events }: ActivityFeedProps) {
  const ongoing = ongoingProblems(view);

  return (
    <section className="section" aria-labelledby="activity-title">
      <div className="section__header">
        <h2 className="section__title" id="activity-title">System activity</h2>
        <p className="section__subtitle">
          Outages, recoveries, buffered data and security events, newest first.
        </p>
      </div>

      <div className={`activity-now activity-now--${ongoing.length ? 'problem' : 'clear'}`}>
        <span className="activity-now__label">Right now</span>
        {ongoing.length ? (
          <ul className="activity-now__list">
            {ongoing.map((problem) => (
              <li key={problem.key} className={`activity-now__item activity-now__item--${problem.tone}`}>
                {problem.text}
              </li>
            ))}
          </ul>
        ) : (
          <span className="activity-now__clear">No outages. Every meter and the gateway uplink are connected.</span>
        )}
      </div>

      {events.length ? (
        <ol className="activity-list">
          {events.map((event) => (
            <li key={event.id} className={`activity-item activity-item--${event.tone}`}>
              <time className="activity-item__time" dateTime={event.at}>{formatTime(event.at)}</time>
              <span className={`activity-item__kind activity-item__kind--${event.kind}`}>{KIND_LABEL[event.kind]}</span>
              <span className="activity-item__body">
                <span className="activity-item__title">{event.title}</span>
                {event.detail && <span className="activity-item__detail">{event.detail}</span>}
              </span>
            </li>
          ))}
        </ol>
      ) : (
        <p className="meter-grid__empty">No events yet. They appear here as they happen.</p>
      )}
    </section>
  );
}
