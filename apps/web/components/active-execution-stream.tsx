'use client';

import { useSocket } from './socket-provider';
import { Card, EmptyState } from './ui';

const STEPS: Record<string, string> = {
  PR_QUEUED: 'PR queued',
  PR_DEQUEUED: 'Dequeued by worker',
  DIFF_FETCHED: 'Diff fetched',
  RAG_QUERY_START: 'RAG query…',
  RAG_QUERY_END: 'RAG rules matched',
  SECURITY_SCAN: 'Security Auditor',
  PERF_SCAN: 'Performance Analyst',
  TEST_GEN: 'Unit Test Generator',
  COMMENTS_POSTED: 'Comments posted to GitHub',
  STATUS_UPDATED: 'Commit status updated',
  COMPLETED: 'Scan completed',
  FAILED: 'Scan failed',
};

export function ActiveExecutionStream() {
  const { events, connection } = useSocket();
  const recent = events.slice(0, 40);

  return (
    <Card title="Live Execution Stream" className="stream-card">
      {connection !== 'connected' && <p className="muted">Connecting to realtime stream…</p>}
      {connection === 'connected' && recent.length === 0 && (
        <EmptyState message="No pipeline events yet. Open a PR to see it stream live." />
      )}
      {recent.length > 0 && (
        <ul className="stream">
          {recent.map((e, i) => (
            <li key={`${e.job_id}-${e.timestamp}-${i}`} className="stream-row">
              <span className="stream-time">{new Date(e.timestamp).toLocaleTimeString()}</span>
              <span className={`stream-event ev-${e.event.toLowerCase()}`}>{e.event}</span>
              <span className="stream-label">
                {STEPS[e.event] ?? e.event}
                {e.data && typeof e.data === 'object' && 'pr_number' in (e.data as object) ? (
                  <span className="stream-pr"> · PR #{(e.data as { pr_number: number }).pr_number}</span>
                ) : null}
              </span>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
