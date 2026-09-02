'use client';

import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { StatusBadge } from './status-badge';
import { SeverityBadge } from './severity-badge';
import { Spinner, EmptyState } from './ui';
import type { ReviewReport } from '@/lib/types';

interface Props {
  /** When true, fetches up to 50 reports and hides the "View all" link (used on /reports) */
  showAll?: boolean;
}

export function RecentPRsTable({ showAll = false }: Props) {
  const limit = showAll ? 50 : 20;

  const { data, isLoading, isError } = useQuery<ReviewReport[]>({
    queryKey: ['reports', limit],
    queryFn: async () => {
      const res = await fetch(`/api/proxy/agent/api/v1/reports?limit=${limit}`);
      if (!res.ok) throw new Error('reports failed');
      return res.json();
    },
    refetchInterval: 10_000,
  });

  return (
    <div className="card">
      <div className="card-header">
        <h3 className="card-title">{showAll ? 'All PR Scans' : 'Recent PR Scans'}</h3>
        {!showAll && (
          <Link href="/reports" className="btn btn-ghost">
            View all
          </Link>
        )}
      </div>
      <div className="card-body" style={{ padding: '0' }}>
        {isLoading && (
          <p className="empty-state" style={{ padding: '1rem' }}>
            <Spinner /> Loading…
          </p>
        )}
        {isError && (
          <EmptyState message="Could not load reports. Is the agent service running?" />
        )}
        {data && data.length === 0 && (
          <EmptyState message="No scans yet. Open a PR with the GitHub App installed." />
        )}
        {data && data.length > 0 && (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>Repository</th>
                  <th>PR</th>
                  <th>Status</th>
                  <th>Issues</th>
                  <th>Started</th>
                </tr>
              </thead>
              <tbody>
                {data.map((r) => {
                  const highestSev = r.vulnerabilities[0]?.severity ?? null;
                  return (
                    <tr key={r.id}>
                      <td>{r.repo_name}</td>
                      <td>
                        <Link href={`/reports/${r.id}`}>#{r.pr_number}</Link>
                      </td>
                      <td>
                        <StatusBadge status={r.status} />
                      </td>
                      <td>
                        <span style={{ marginRight: '0.4rem' }}>
                          {r.vulnerabilities.length} vuln
                        </span>
                        {highestSev && <SeverityBadge severity={highestSev} />}
                      </td>
                      <td style={{ color: 'var(--muted)', fontSize: '0.8rem' }}>
                        {new Date(r.created_at).toLocaleString()}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
