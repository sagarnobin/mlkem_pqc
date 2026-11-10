import type { EncryptionMode } from '../../types';

interface ModeChipProps {
  mode: EncryptionMode;
}

const MODE_COLORS: Record<EncryptionMode, string> = {
  'ML-KEM':    'var(--mode-mlkem)',
  'Hybrid':    'var(--mode-hybrid)',
  'Classical': 'var(--mode-classical)',
};

export function ModeChip({ mode }: ModeChipProps) {
  return (
    <span className="mode-chip">
      <span
        className="mode-chip__dot"
        style={{ background: MODE_COLORS[mode] }}
      />
      {mode}
    </span>
  );
}