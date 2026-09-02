import type { ReportStatus } from '@/lib/types';

const tones: Record<ReportStatus, string> = {
  PENDING: 'badge-muted',
  IN_PROGRESS: 'badge-info',
  COMPLETED: 'badge-good',
  FAILED: 'badge-critical',
};

export function StatusBadge({ status }: { status: ReportStatus }) {
  return <span className={`badge ${tones[status] ?? 'badge-muted'}`}>{status}</span>;
}
