import { Suspense } from 'react';
import { QueueMetricsCard } from '@/components/queue-metrics-card';
import { ActiveExecutionStream } from '@/components/active-execution-stream';
import { VulnerabilitySummaryChart } from '@/components/vulnerability-summary-chart';
import { RecentPRsTable } from '@/components/recent-prs-table';

export default function DashboardPage() {
  return (
    <>
      <div className="report-header">
        <h1>Live Dashboard</h1>
      </div>

      {/* Top stats row */}
      <div className="grid grid-2" style={{ marginBottom: '1rem' }}>
        <Suspense fallback={null}>
          <QueueMetricsCard />
        </Suspense>
        <Suspense fallback={null}>
          <VulnerabilitySummaryChart />
        </Suspense>
      </div>

      {/* Stream + recent table */}
      <div className="dash-cols">
        <Suspense fallback={null}>
          <RecentPRsTable />
        </Suspense>
        <Suspense fallback={null}>
          <ActiveExecutionStream />
        </Suspense>
      </div>
    </>
  );
}
