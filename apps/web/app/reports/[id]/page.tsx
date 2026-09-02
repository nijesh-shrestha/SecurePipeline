import { notFound } from 'next/navigation';
import { getReport } from '@/lib/api';
import { StatusBadge } from '@/components/status-badge';
import { SeverityBadge } from '@/components/severity-badge';
import { VulnerabilityCard } from '@/components/vulnerability-card';
import { AgentExecutionTree } from '@/components/agent-execution-tree';
import { DiffViewer } from '@/components/diff-viewer';
import { GeneratedTestsBlock } from '@/components/generated-tests-block';
import { LogTerminal } from '@/components/log-terminal';

interface Props {
  params: Promise<{ id: string }>;
}

export async function generateMetadata({ params }: Props) {
  const { id } = await params;
  return { title: `Report ${id.slice(0, 8)} — SecurePipeline` };
}

export default async function ReportDetailPage({ params }: Props) {
  const { id } = await params;

  let report;
  try {
    report = await getReport(id);
  } catch {
    notFound();
  }

  const criticals = report.vulnerabilities.filter((v) => v.severity === 'CRITICAL').length;
  const highs = report.vulnerabilities.filter((v) => v.severity === 'HIGH').length;
  const perfIssues = report.performance_issues ?? [];

  return (
    <>
      {/* ── Header ─────────────────────────────────────────────── */}
      <div className="report-header">
        <div>
          <h1>
            {report.repo_name}{' '}
            <span className="muted" style={{ fontWeight: 400 }}>#{report.pr_number}</span>
          </h1>
          <p className="muted" style={{ fontSize: '0.82rem', marginTop: '0.2rem' }}>
            commit{' '}
            <code style={{ fontFamily: 'var(--mono)' }}>{report.commit_sha.slice(0, 8)}</code>
            {' · '}created {new Date(report.created_at).toLocaleString()}
            {report.execution_time_ms != null &&
              ` · completed in ${(report.execution_time_ms / 1000).toFixed(1)}s`}
          </p>
        </div>
        <StatusBadge status={report.status} />
      </div>

      {/* ── Summary chips ───────────────────────────────────────── */}
      <div className="grid grid-4" style={{ marginBottom: '1.25rem' }}>
        <div className="stat">
          <div className="stat-value tone-critical">{criticals}</div>
          <div className="stat-label">Critical</div>
        </div>
        <div className="stat">
          <div className="stat-value tone-high">{highs}</div>
          <div className="stat-label">High</div>
        </div>
        <div className="stat">
          <div className="stat-value">{report.vulnerabilities.length}</div>
          <div className="stat-label">Vulnerabilities</div>
        </div>
        <div className="stat">
          <div className="stat-value">{perfIssues.length}</div>
          <div className="stat-label">Perf issues</div>
        </div>
      </div>

      {/* ── Two-column: tree + log ───────────────────────────────── */}
      <div className="dash-cols" style={{ marginBottom: '1.25rem' }}>
        <AgentExecutionTree
          prId={report.pr_number}
          initialDone={report.status === 'COMPLETED' || report.status === 'FAILED'}
        />
        <LogTerminal prId={report.pr_number} />
      </div>

      {/* ── Vulnerabilities ─────────────────────────────────────── */}
      {report.vulnerabilities.length > 0 && (
        <section style={{ marginBottom: '1.25rem' }}>
          <h2 className="section-title">
            Security findings
            <span className="badge badge-critical" style={{ marginLeft: '0.5rem' }}>
              {report.vulnerabilities.length}
            </span>
          </h2>
          {report.vulnerabilities.map((v, i) => (
            <VulnerabilityCard key={i} vuln={v} />
          ))}
        </section>
      )}

      {/* ── Performance issues ──────────────────────────────────── */}
      {perfIssues.length > 0 && (
        <section style={{ marginBottom: '1.25rem' }}>
          <h2 className="section-title">
            Performance findings
            <span className="badge badge-high" style={{ marginLeft: '0.5rem' }}>
              {perfIssues.length}
            </span>
          </h2>
          {perfIssues.map((p, i) => (
            <div key={i} className="card" style={{ marginBottom: '0.5rem' }}>
              <div className="card-header">
                <SeverityBadge severity={p.severity} />
                <span style={{ fontWeight: 600, marginLeft: '0.5rem' }}>{p.kind}</span>
                <span
                  className="muted"
                  style={{
                    marginLeft: 'auto',
                    fontSize: '0.78rem',
                    fontFamily: 'var(--mono)',
                  }}
                >
                  {p.file_path}:{p.line_number}
                </span>
              </div>
              <div className="card-body">
                <p style={{ margin: '0 0 0.4rem' }}>{p.description}</p>
                <p className="muted" style={{ fontSize: '0.82rem', margin: 0 }}>
                  {p.recommendation}
                </p>
              </div>
            </div>
          ))}
        </section>
      )}

      {/* ── Diff viewer ─────────────────────────────────────────── */}
      {report.diff && (
        <section style={{ marginBottom: '1.25rem' }}>
          <h2 className="section-title">Diff</h2>
          <DiffViewer diff={report.diff} />
        </section>
      )}

      {/* ── Generated tests ─────────────────────────────────────── */}
      {report.generated_tests && (
        <section style={{ marginBottom: '1.25rem' }}>
          <h2 className="section-title">Generated tests</h2>
          <GeneratedTestsBlock tests={report.generated_tests} />
        </section>
      )}
    </>
  );
}
