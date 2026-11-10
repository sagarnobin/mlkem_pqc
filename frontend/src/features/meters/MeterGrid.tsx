import type { MeterData } from '../../types';
import { MeterCard } from './MeterCard';

interface MeterGridProps {
  meters: MeterData[];
}

export function MeterGrid({ meters }: MeterGridProps) {
  return (
    <section className="section">
      <div className="section__header">
        <h2 className="section__title">Every meter</h2>
        <p className="section__subtitle">
          Readings, recent trends, encryption mode on each hop, and recommended next steps.
          Each meter is represented individually.
        </p>
      </div>
      <div className="meter-grid">
        {meters.map((meter) => (
          <MeterCard key={meter.id} meter={meter} />
        ))}
      </div>
    </section>
  );
}