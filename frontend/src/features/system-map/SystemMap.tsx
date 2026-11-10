import type { EncryptionMode, SystemLink } from '../../types';

interface SystemMapProps {
  links: readonly [SystemLink, SystemLink, SystemLink, SystemLink];
}

const MODE_CLASS: Record<EncryptionMode | 'Mixed' | 'TLS' | 'External', string> = {
  'ML-KEM': 'mlkem',
  Hybrid: 'hybrid',
  Classical: 'classical',
  Mixed: 'mixed',
  TLS: 'tls',
  External: 'external',
};

interface NodeProps {
  title: string;
  lines: string[];
  className?: string;
}

function MapNode({ title, lines, className = '' }: NodeProps) {
  return (
    <article className={`sysmap__node ${className}`.trim()}>
      <span className="sysmap__node-title">{title}</span>
      {lines.map((line) => (
        <span className="sysmap__node-line" key={line}>{line}</span>
      ))}
    </article>
  );
}

interface LinkProps {
  link: SystemLink;
  number: number;
  summaryClass?: string;
  showSummary?: boolean;
}

function MapLink({ link, number, summaryClass = '', showSummary = false }: LinkProps) {
  return (
    <div className={`sysmap__connection ${summaryClass}`.trim()}>
      <div className="sysmap__connection-line" aria-hidden="true">
        <span
          className={[
            'sysmap__arrow-line',
            `sysmap__arrow-line--${MODE_CLASS[link.mode]}`,
            `sysmap__arrow-line--${link.direction}`,
          ].join(' ')}
        />
      </div>
      {showSummary && (
        <div className="sysmap__link-summary">
          <strong>Link {number}: {link.label}</strong>
          <span>{link.detail}</span>
        </div>
      )}
    </div>
  );
}

function LinkSummary({ link, number, className }: LinkProps & { className: string }) {
  return (
    <div className={`sysmap__link-summary ${className}`}>
      <strong>Link {number}: {link.label}</strong>
      <span>{link.detail}</span>
      <span className="sysmap__direction">
        {link.direction === 'bidirectional' ? '↔ Bidirectional' : `→ ${link.direction}`}
      </span>
    </div>
  );
}

export function SystemMap({ links }: SystemMapProps) {
  const [meterGateway, gatewayApi, apiSupabase, dashboardApi] = links;

  return (
    <section className="section">
      <div className="section__header">
        <h2 className="section__title">How the system is connected right now</h2>
        <p className="section__subtitle">
          Components communicate through their neighbouring services.
        </p>
      </div>

      <div className="sysmap__frame">
        <div className="sysmap__banner">
          <div>
            <strong>System connections</strong>
            <p>Arrows show the direction of data and control flow.</p>
          </div>
        </div>

        <div className="sysmap__topology">
          <div className="sysmap__dashboard">
            <MapNode
              title="Dashboard"
              lines={['Web interface']}
              className="sysmap__node--dashboard"
            />
            <MapLink
              link={dashboardApi}
              number={4}
              summaryClass="sysmap__connection--vertical"
              showSummary
            />
          </div>

          <div className="sysmap__network" aria-label="System components and connections">
            <MapNode title="Meters" lines={['Telemetry sources']} />
            <MapLink link={meterGateway} number={1} summaryClass="sysmap__connection--meters" />
            <MapNode title="Gateway" lines={['Message routing and transformation']} />
            <MapLink link={gatewayApi} number={2} summaryClass="sysmap__connection--gateway" />
            <MapNode title="FastAPI server" lines={['API and application services']} />
            <MapLink link={apiSupabase} number={3} summaryClass="sysmap__connection--supabase" />
            <MapNode title="Supabase" lines={['Database and persistence']} />
          </div>

          <div className="sysmap__traffic">
            <span>readings up · commands down</span>
            <span>table up · commands down</span>
            <span>data sync</span>
          </div>

          <div className="sysmap__link-summaries">
            <LinkSummary link={meterGateway} number={1} className="sysmap__link-summary--meters" />
            <LinkSummary link={gatewayApi} number={2} className="sysmap__link-summary--gateway" />
            <LinkSummary link={apiSupabase} number={3} className="sysmap__link-summary--supabase" />
          </div>
        </div>
      </div>
    </section>
  );
}
