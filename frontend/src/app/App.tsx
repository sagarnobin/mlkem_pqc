import { MeterGrid } from '../features/meters/MeterGrid';
import { SystemMap } from '../features/system-map/SystemMap';
import { sampleMeters } from '../mocks/meterData';
import { systemLinks } from '../mocks/dashboardData';

function App() {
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
        <span className="app-header__status">
          <span className="app-header__status-dot" />
          Demo data
        </span>
      </header>

      <SystemMap links={systemLinks} />
      <MeterGrid meters={sampleMeters} />
    </main>
  );
}

export default App;
