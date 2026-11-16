import type { EncryptionMode } from '../../types';

interface ModeChipProps {
  mode: EncryptionMode | null;
}

const MODE_COLORS: Record<EncryptionMode, string> = {
  'ML-KEM':    'var(--mode-mlkem)',
  'Hybrid':    'var(--mode-hybrid)',
  'Classical': 'var(--mode-classical)',
};

export function ModeChip({ mode }: ModeChipProps) {
  return (
    <span className={mode ? 'mode-chip' : 'mode-chip mode-chip--none'}>
      <span
        className="mode-chip__dot"
        style={{ background: mode ? MODE_COLORS[mode] : 'transparent' }}
      />
      {mode ?? 'No link'}
    </span>
  );
}
