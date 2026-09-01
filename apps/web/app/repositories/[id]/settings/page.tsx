import { notFound } from 'next/navigation';
import { listRepositories } from '@/lib/api';

interface Props {
  params: Promise<{ id: string }>;
}

export async function generateMetadata({ params }: Props) {
  const { id } = await params;
  const repos = await listRepositories().catch(() => []);
  const repo = repos.find((r) => String(r.id) === id);
  return { title: repo ? `${repo.full_name} settings — SecurePipeline` : 'Repo settings' };
}

export default async function RepositorySettingsPage({ params }: Props) {
  const { id } = await params;

  const repos = await listRepositories().catch(() => []);
  const repo = repos.find((r) => String(r.id) === id);
  if (!repo) notFound();

  const fields: { label: string; value: string }[] = [
    { label: 'Repository', value: repo.full_name },
    { label: 'GitHub Repo ID', value: String(repo.github_repo_id) },
    { label: 'Default branch', value: repo.default_branch },
    { label: 'Active', value: repo.is_active ? 'Yes' : 'No' },
    { label: 'Internal ID', value: String(repo.id) },
    { label: 'Connected since', value: new Date(repo.created_at).toLocaleString() },
  ];

  return (
    <>
      <div className="report-header">
        <div>
          <h1>Repository settings</h1>
          <p className="muted" style={{ fontSize: '0.82rem', marginTop: '0.2rem' }}>
            {repo.full_name}
          </p>
        </div>
      </div>

      <div className="card" style={{ maxWidth: 640 }}>
        <div className="card-header">
          <h3 className="card-title">Configuration</h3>
          <span className="muted" style={{ fontSize: '0.78rem' }}>Read-only — managed via GitHub App</span>
        </div>
        <div className="card-body">
          {fields.map(({ label, value }) => (
            <div key={label} className="field">
              <label className="label">{label}</label>
              <input className="input" readOnly value={value} />
            </div>
          ))}
        </div>
      </div>

      <div className="card" style={{ maxWidth: 640, marginTop: '1rem' }}>
        <div className="card-header">
          <h3 className="card-title">Webhook events</h3>
        </div>
        <div className="card-body">
          <p className="muted" style={{ fontSize: '0.85rem' }}>
            SecurePipeline listens for <code>pull_request</code> events (opened, synchronize,
            reopened). The webhook URL and secret are configured in your GitHub App settings and
            verified via HMAC-SHA256 on every delivery. No additional configuration is required
            per repository.
          </p>
        </div>
      </div>
    </>
  );
}
