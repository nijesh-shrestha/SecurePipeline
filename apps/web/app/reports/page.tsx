import { Suspense } from 'react';
import { RecentPRsTable } from '@/components/recent-prs-table';

export const metadata = { title: 'Reports — SecurePipeline' };

export default function ReportsPage() {
  return (
    <>
      <div className="report-header">
        <h1>Reports</h1>
        <p className="muted">All PR security scans across every connected repository.</p>
      </div>
      <Suspense fallback={null}>
        <RecentPRsTable showAll />
      </Suspense>
    </>
  );
}
