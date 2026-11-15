import { useCallback, useEffect, useState } from 'react';
import { MeterGrid } from '../features/meters/MeterGrid';
import { SystemMap } from '../features/system-map/SystemMap';
import { sampleMeters } from '../mocks/meterData';
import { systemLinks } from '../mocks/dashboardData';

const API_BASE_URL = 'http://localhost:8000';

type BackendStatus = 'checking' | 'online' | 'offline';

function App() {
  const [backendStatus, setBackendStatus] = useState<BackendStatus>('checking');
  const [backendEnvironment, setBackendEnvironment] = useState<string | null>(null);
  const [backendError, setBackendError] = useState<string | null>(null);

  const checkBackend = useCallback(async () => {
    setBackendStatus('checking');
    setBackendError(null);

    try {
      const response = await fetch(`${API_BASE_URL}/health`, {
        headers: { Accept: 'application/json' },
      });
      if (!response.ok) {
        throw new Error(`Health check failed with HTTP ${response.status}`);
      }

      const payload: unknown = await response.json();
      if (
        typeof payload !== 'object'
        || payload === null
        || !('status' in payload)
        || payload.status !== 'ok'
      ) {
        throw new Error('The backend returned an unexpected health response');
      }

      setBackendStatus('online');
      setBackendEnvironment(
        'env' in payload && typeof payload.env === 'string' ? payload.env : 'unknown',
      );
    } catch (error) {
      setBackendStatus('offline');
      setBackendEnvironment(null);
      setBackendError(error instanceof Error ? error.message : 'Unable to reach the backend');
    }
  }, []);

  useEffect(() => {
    const initialCheckId = window.setTimeout(() => {
      void checkBackend();
    }, 0);
    const intervalId = window.setInterval(() => {
      void checkBackend();
    }, 30_000);

    return () => {
      window.clearTimeout(initialCheckId);
      window.clearInterval(intervalId);
    };
  }, [checkBackend]);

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
        <span className={`app-header__status app-header__status--${backendStatus}`} aria-live="polite">
          <span className="app-header__status-dot" />
          {backendStatus === 'checking' && 'Checking API'}
          {backendStatus === 'online' && 'API connected'}
          {backendStatus === 'offline' && 'API unavailable'}
        </span>
      </header>

      <section className="welcome-panel" aria-labelledby="welcome-title">
        <div className="welcome-panel__intro">
          <p className="welcome-panel__eyebrow">POST-QUANTUM SECURITY · LIVE BACKEND CHECK</p>
          <h2 className="welcome-panel__title" id="welcome-title">
            Welcome to your security command center.
          </h2>
          <p className="welcome-panel__description">
            Keep an eye on your post-quantum migration and the services protecting your device fleet.
            The dashboard below currently uses sample meter data.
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
              onClick={() => void checkBackend()}
              disabled={backendStatus === 'checking'}
            >
              {backendStatus === 'checking' ? 'Checking…' : 'Check connection'}
            </button>
          </div>
        </div>

        <aside className={`backend-card backend-card--${backendStatus}`} aria-live="polite">
          <div className="backend-card__heading">
            <span className="backend-card__indicator" aria-hidden="true" />
            <span>BACKEND STATUS</span>
          </div>
          <p className="backend-card__status">
            {backendStatus === 'checking' && 'Connecting to your API'}
            {backendStatus === 'online' && 'Your API is online'}
            {backendStatus === 'offline' && 'Could not reach your API'}
          </p>
          <code className="backend-card__url">{API_BASE_URL}</code>
          {backendStatus === 'online' && (
            <p className="backend-card__detail">Environment: {backendEnvironment}</p>
          )}
          {backendError && <p className="backend-card__error">{backendError}</p>}
        </aside>
      </section>

      <p className="dashboard-caption">DEMO OVERVIEW · SAMPLE METER DATA</p>
      <SystemMap links={systemLinks} />
      <MeterGrid meters={sampleMeters} />
    </main>
  );
}

export default App;
