import { notFound } from 'next/navigation';
import Link from 'next/link';
import { listRepositories, listReports } from '@/lib/api';
import { StatusBadge } from '@/components/status-badge';
import { RepositorySocketSubscription } from '@/components/socket-provider';

interface Props {
  params: Promise<{ id: string }>;
}

export async function generateMetadata({ params }: Props) {
  const { id } = await params;
  const repos = await listRepositories().catch(() => []);
  const repo = repos.find((r) => String(r.id) === id);
  return { title: repo ? `${repo.full_name} — SecurePipeline` : 'Repository' };
}

export default async function RepositoryDetailPage({ params }: Props) {
  const { id } = await params;

  const [repos, allReports] = await Promise.all([
    listRepositories().catch(() => []),
    listReports().catch(() => []),
  ]);

  const repo = repos.find((r) => String(r.id) === id);
  if (!repo) notFound();

  const reports = allReports
    .filter((r) => String(r.repo_id) === id)
    .sort((a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime())
    .slice(0, 20);

  return (
    <>
      <RepositorySocketSubscription githubRepoId={repo.github_repo_id} />
      <div className="report-header">
        <div>
          <h1>{repo.full_name}</h1>
          <p className="muted" style={{ fontSize: '0.82rem', marginTop: '0.2rem' }}>
            Default branch: <code style={{ fontFamily: 'var(--mono)' }}>{repo.default_branch}</code>
            {' · '}
            <span className={repo.is_active ? 'badge badge-good' : 'badge badge-muted'}>
              {repo.is_active ? 'Active' : 'Disabled'}
            </span>
          </p>
        </div>
        <Link href={`/repositories/${id}/settings`} className="btn btn-ghost">
          Settings
        </Link>
      </div>

      {/* Stats row */}
      <div className="grid grid-3" style={{ marginBottom: '1.25rem' }}>
        <div className="stat">
          <div className="stat-value">{repo.report_count}</div>
          <div className="stat-label">Total scans</div>
        </div>
        <div className="stat">
          <div className="stat-value">{reports.filter((r) => r.status === 'COMPLETED').length}</div>
          <div className="stat-label">Completed</div>
        </div>
        <div className="stat">
          <div className="stat-value">{reports.filter((r) => r.status === 'FAILED').length}</div>
          <div className="stat-label">Failed</div>
        </div>
      </div>

      {/* PR history table */}
      <div className="card">
        <div className="card-header">
          <h3 className="card-title">Scan history</h3>
        </div>
        {reports.length === 0 ? (
          <div className="empty-state">No scans yet for this repository.</div>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>PR</th>
                  <th>Commit</th>
                  <th>Status</th>
                  <th>Vulns</th>
                  <th>Perf</th>
                  <th>Duration</th>
                  <th>Created</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {reports.map((r) => (
                  <tr key={r.id}>
                    <td>#{r.pr_number}</td>
                    <td>
                      <code style={{ fontFamily: 'var(--mono)', fontSize: '0.78rem' }}>
                        {r.commit_sha.slice(0, 8)}
                      </code>
                    </td>
                    <td>
                      <StatusBadge status={r.status} />
                    </td>
                    <td>{r.vulnerabilities.length}</td>
                    <td>{(r.performance_issues ?? []).length}</td>
                    <td className="muted">
                      {r.execution_time_ms != null
                        ? `${(r.execution_time_ms / 1000).toFixed(1)}s`
                        : '—'}
                    </td>
                    <td className="muted" style={{ fontSize: '0.78rem' }}>
                      {new Date(r.created_at).toLocaleDateString()}
                    </td>
                    <td>
                      <Link href={`/reports/${r.id}`} className="btn btn-ghost">
                        View
                      </Link>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </>
  );
}
