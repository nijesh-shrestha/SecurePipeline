'use client';

import { useQuery } from '@tanstack/react-query';
import { useSocket } from './socket-provider';
import type { QueueMetrics } from '@/lib/types';

export function StatusBar() {
  const { connection } = useSocket();
  const { data } = useQuery<QueueMetrics>({
    queryKey: ['metrics'],
    queryFn: async () => {
      const res = await fetch('/api/proxy/agent/api/v1/metrics');
      if (!res.ok) throw new Error('metrics failed');
      return res.json();
    },
    refetchInterval: 5000,
  });

  return (
    <footer className="statusbar">
      <span className={`conn-dot conn-${connection}`} />
      <span className="statusbar-item">Socket: {connection}</span>
      <span className="statusbar-sep" />
      <span className="statusbar-item">Queue depth: {data?.pr_queue_depth ?? '—'}</span>
      <span className="statusbar-item">Dead-letter: {data?.pr_dlq_depth ?? '—'}</span>
      <span className="statusbar-item">Active runs: {data?.active_sessions ?? '—'}</span>
    </footer>
  );
}
