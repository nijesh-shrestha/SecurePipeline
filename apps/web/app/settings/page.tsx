import { getSettings } from '@/lib/api';

export const metadata = { title: 'Settings — SecurePipeline' };

export default async function SettingsPage() {
  let settings;
  try {
    settings = await getSettings();
  } catch {
    settings = null;
  }

  const githubFields = [
    {
      label: 'GitHub App configured',
      value: settings?.github_app_configured ? '✓ Yes' : '✗ Not configured',
      ok: settings?.github_app_configured,
    },
    {
      label: 'GitHub App ID',
      value: settings?.github_app_id ?? '—',
      ok: !!settings?.github_app_id,
    },
  ];

  const geminiFields = [
    {
      label: 'Gemini API configured',
      value: settings?.gemini_configured ? '✓ Yes' : '✗ Not configured',
      ok: settings?.gemini_configured,
    },
  ];

  const agentFields = [
    {
      label: 'Agent worker status',
      value: settings?.agent_status ?? '—',
      ok: settings?.agent_status === 'ok',
    },
  ];

  const envVars = [
    'GITHUB_APP_ID',
    'GITHUB_APP_PRIVATE_KEY',
    'GITHUB_WEBHOOK_SECRET',
    'GEMINI_API_KEY',
    'DATABASE_URL',
    'REDIS_URL',
    'NEXTAUTH_SECRET',
  ];

  return (
    <>
      <div className="report-header">
        <h1>Settings</h1>
        <p className="muted">Platform configuration status — secrets are never exposed here.</p>
      </div>

      {!settings && (
        <div className="card" style={{ marginBottom: '1rem', borderColor: 'var(--critical)' }}>
          <div className="card-body">
            <p style={{ color: 'var(--critical)', margin: 0 }}>
              Could not reach the agent service. Verify it is running and <code>AGENT_SERVICE_URL</code> is set.
            </p>
          </div>
        </div>
      )}

      <div className="grid grid-2" style={{ gap: '1rem', marginBottom: '1rem' }}>
        {/* GitHub App */}
        <div className="card">
          <div className="card-header">
            <h3 className="card-title">GitHub App</h3>
          </div>
          <div className="card-body">
            {githubFields.map(({ label, value, ok }) => (
              <div key={label} className="field">
                <label className="label">{label}</label>
                <input
                  className="input"
                  readOnly
                  value={value}
                  style={{ color: ok ? 'var(--low)' : 'var(--critical)' }}
                />
              </div>
            ))}
          </div>
        </div>

        {/* Gemini + Agent */}
        <div className="card">
          <div className="card-header">
            <h3 className="card-title">Gemini &amp; Agent</h3>
          </div>
          <div className="card-body">
            {[...geminiFields, ...agentFields].map(({ label, value, ok }) => (
              <div key={label} className="field">
                <label className="label">{label}</label>
                <input
                  className="input"
                  readOnly
                  value={value}
                  style={{ color: ok ? 'var(--low)' : 'var(--critical)' }}
                />
              </div>
            ))}
          </div>
        </div>
      </div>

      {/* Required env vars reference */}
      <div className="card" style={{ maxWidth: 640 }}>
        <div className="card-header">
          <h3 className="card-title">Required environment variables</h3>
          <span className="muted" style={{ fontSize: '0.78rem' }}>Set in <code>.env</code> or K8s Secret</span>
        </div>
        <div className="card-body">
          <ul style={{ margin: 0, paddingLeft: '1.25rem', fontSize: '0.85rem' }}>
            {envVars.map((v) => (
              <li key={v} style={{ fontFamily: 'var(--mono)', marginBottom: '0.35rem' }}>{v}</li>
            ))}
          </ul>
          <p className="muted" style={{ fontSize: '0.78rem', marginTop: '0.75rem', marginBottom: 0 }}>
            See <code>.env.example</code> in the repository root for documentation on each variable.
          </p>
        </div>
      </div>
    </>
  );
}
