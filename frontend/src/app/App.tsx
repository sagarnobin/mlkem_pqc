import { API_BASE_URL, api } from '../api/client';
import type { MeterAction } from '../types';
import { ActivityFeed } from '../features/activity/ActivityFeed';
import { FleetSummary } from '../features/fleet/FleetSummary';
import { MeterGrid } from '../features/meters/MeterGrid';
import { SystemMap } from '../features/system-map/SystemMap';
import { useBackendHealth } from '../hooks/useBackendHealth';
import { useLiveFleet, type LiveStatus } from '../hooks/useLiveFleet';

const LIVE_LABEL: Record<LiveStatus, string> = {
  loading: 'LOADING LIVE DATA',
  live: 'LIVE',
  stale: 'CONNECTION LOST · SHOWING LAST KNOWN DATA',
  error: 'LIVE DATA UNAVAILABLE',
};

function formatUpdated(date: Date | null): string {
  return date
    ? date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false })
    : '—';
}

/**
 * Send a meter's button action to the API. The API answers 202 once the gateway has the
 * command; the meter's new state then arrives over the live feed like any other change.
 */
async function sendMeterAction(meterId: string, action: MeterAction): Promise<void> {
  if (action === 'Roll back') await api.rollback(meterId);
  else await api.migrate(meterId);
}

async function renewMeterKeys(): Promise<void> {
  await api.renewKeys();
}

function App() {
  const health = useBackendHealth();
  const fleet = useLiveFleet();

  return (
    <main className="app-shell">
      <header className="app-header">
        <div className="app-header__brand">
          <span className="app-header__mark" aria-hidden="true">PQC</span>
          <div>
            <p className="app-header__eyebrow">POST-QUANTUM SECURITY</p>
            <h1 className="app-header__title">Security monitor</h1>
          </div>
        </div>
        <span className={`app-header__status app-header__status--${health.status}`} aria-live="polite">
          <span className="app-header__status-dot" />
          {health.status === 'checking' && 'Checking API'}
          {health.status === 'online' && 'API connected'}
          {health.status === 'offline' && 'API unavailable'}
        </span>
      </header>

      <section className="welcome-panel" aria-labelledby="welcome-title">
        <div className="welcome-panel__intro">
          <p className="welcome-panel__eyebrow">POST-QUANTUM SECURITY · LIVE FLEET DATA</p>
          <h2 className="welcome-panel__title" id="welcome-title">
            Welcome to your security command center.
          </h2>
          <p className="welcome-panel__description">
            Keep an eye on your post-quantum migration and the services protecting your device fleet.
            Meter readings, encryption modes and alerts below come live from the API.
          </p>
          <div className="welcome-panel__actions">
            <a
              className="welcome-panel__docs-link"
              href={`${API_BASE_URL}/docs`}
              target="_blank"
              rel="noreferrer"
            >
              Explore API docs <span aria-hidden="true">↗</span>
            </a>
            <button
              className="welcome-panel__retry"
              type="button"
              onClick={() => {
                void health.check();
                fleet.refresh();
              }}
              disabled={health.status === 'checking'}
            >
              {health.status === 'checking' ? 'Checking…' : 'Check connection'}
            </button>
          </div>
        </div>

        <aside className={`backend-card backend-card--${health.status}`} aria-live="polite">
          <div className="backend-card__heading">
            <span className="backend-card__indicator" aria-hidden="true" />
            <span>BACKEND STATUS</span>
          </div>
          <p className="backend-card__status">
            {health.status === 'checking' && 'Connecting to your API'}
            {health.status === 'online' && 'Your API is online'}
            {health.status === 'offline' && 'Could not reach your API'}
          </p>
          <code className="backend-card__url">{API_BASE_URL}</code>
          {health.status === 'online' && (
            <p className="backend-card__detail">Environment: {health.environment}</p>
          )}
          {health.error && <p className="backend-card__error">{health.error}</p>}
        </aside>
      </section>

      <p className={`dashboard-caption dashboard-caption--${fleet.status}`} aria-live="polite">
        <span className="dashboard-caption__dot" aria-hidden="true" />
        {LIVE_LABEL[fleet.status]}
        {fleet.status === 'live' && (fleet.transport === 'websocket' ? ' · PUSHED' : ' · POLLING')}
        {fleet.lastUpdated && ` · UPDATED ${formatUpdated(fleet.lastUpdated)}`}
        {fleet.error && fleet.status !== 'live' && (
          <span className="dashboard-caption__error"> · {fleet.error}</span>
        )}
      </p>

      {fleet.view ? (
        <>
          <FleetSummary summary={fleet.view.summary} />
          <SystemMap links={fleet.view.links} />
          <ActivityFeed view={fleet.view} events={fleet.activity} />
          <MeterGrid
            meters={fleet.view.meters}
            onAction={sendMeterAction}
            onAcknowledge={fleet.acknowledgeFallbacks}
            onRenewKeys={renewMeterKeys}
          />
        </>
      ) : (
        <section className="section">
          <p className="meter-grid__empty">
            {fleet.status === 'loading'
              ? 'Loading fleet status from the API…'
              : 'Could not load fleet status. Start the backend and the dashboard will connect automatically.'}
          </p>
        </section>
      )}
    </main>
  );
}

export default App;
