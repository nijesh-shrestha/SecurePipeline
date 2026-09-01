import type { Severity } from '@/lib/types';

const tones: Record<Severity, string> = {
  CRITICAL: 'badge-critical',
  HIGH: 'badge-high',
  MEDIUM: 'badge-medium',
  LOW: 'badge-low',
};

export function SeverityBadge({ severity }: { severity: Severity }) {
  return <span className={`badge ${tones[severity] ?? 'badge-low'}`}>{severity}</span>;
}
