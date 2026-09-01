'use client';

import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { StatusBadge } from './status-badge';
import { Spinner, EmptyState } from './ui';
import type { Repository } from '@/lib/types';

export function RepositoryList() {
  const { data, isLoading, isError } = useQuery<Repository[]>({
    queryKey: ['repositories'],
    queryFn: async () => {
      const res = await fetch('/api/proxy/agent/api/v1/repositories');
      if (!res.ok) throw new Error('repos failed');
      return res.json();
    },
    refetchInterval: 15_000,
  });

  if (isLoading) return <Spinner />;
  if (isError)
    return <EmptyState message="Could not load repositories. Is the agent service running?" />;
  if (!data?.length)
    return (
      <EmptyState message="No repositories tracked yet. Open a PR with the GitHub App installed." />
    );

  return (
    <div className="card">
      <div className="card-header">
        <h3 className="card-title">Repositories</h3>
      </div>
      <div className="table-wrap">
        <table className="table">
          <thead>
            <tr>
              <th>Repository</th>
              <th>Default branch</th>
              <th>Scans</th>
              <th>Last status</th>
              <th>Active</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {data.map((r) => (
              <tr key={r.id}>
                <td>
                  <Link href={`/repositories/${r.id}`}>{r.full_name}</Link>
                </td>
                <td style={{ fontFamily: 'var(--mono)', fontSize: '0.82rem' }}>
                  {r.default_branch}
                </td>
                <td>{r.report_count}</td>
                <td>
                  {r.last_status ? (
                    <StatusBadge status={r.last_status} />
                  ) : (
                    <span className="muted">—</span>
                  )}
                </td>
                <td>
                  <span className={r.is_active ? 'badge badge-good' : 'badge badge-muted'}>
                    {r.is_active ? 'Active' : 'Disabled'}
                  </span>
                </td>
                <td>
                  <Link href={`/repositories/${r.id}/settings`} className="btn btn-ghost">
                    Settings
                  </Link>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
