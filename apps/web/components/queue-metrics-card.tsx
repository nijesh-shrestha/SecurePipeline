'use client';

import { useQuery } from '@tanstack/react-query';
import { Card, Stat } from './ui';
import type { QueueMetrics } from '@/lib/types';

export function QueueMetricsCard() {
  const { data, isError, isLoading } = useQuery<QueueMetrics>({
    queryKey: ['metrics'],
    queryFn: async () => {
      const res = await fetch('/api/proxy/agent/api/v1/metrics');
      if (!res.ok) throw new Error('metrics failed');
      return res.json();
    },
    refetchInterval: 5000,
  });

  return (
    <Card title="Queue & Worker Health">
      {isLoading ? (
        <p className="muted">Loading…</p>
      ) : isError ? (
        <p className="empty-state">Agent service unreachable (start `docker compose up`).</p>
      ) : (
        <div className="grid grid-3">
          <Stat label="Queued PRs" value={data?.pr_queue_depth ?? 0} />
          <Stat
            label="Dead-letter"
            value={data?.pr_dlq_depth ?? 0}
            tone={data && data.pr_dlq_depth > 0 ? 'bad' : 'good'}
          />
          <Stat label="Active runs" value={data?.active_sessions ?? 0} />
        </div>
      )}
    </Card>
  );
}
