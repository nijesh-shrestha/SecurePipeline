/**
 * Shared domain types for the dashboard.
 *
 * Mirrors the contracts defined in `Database_Schema_and_Data_Model.md` §3/§4
 * and the gateway's `AgentEvent` shape (Tech_Stack_and_Architecture_Spec.md §5.3).
 */

export type ReportStatus = 'PENDING' | 'IN_PROGRESS' | 'COMPLETED' | 'FAILED';

export type Severity = 'CRITICAL' | 'HIGH' | 'MEDIUM' | 'LOW';

export interface Vulnerability {
  severity: Severity;
  category: string;
  file_path: string;
  line_number: number;
  description: string;
  recommendation: string;
  rule_id?: number;
  rule_title?: string;
}

export interface PerformanceIssue {
  severity: Severity;
  kind: string;
  file_path: string;
  line_number: number;
  description: string;
  recommendation: string;
}

export interface Repository {
  id: number;
  github_repo_id: number;
  full_name: string;
  default_branch: string;
  is_active: boolean;
  created_at: string;
  report_count: number;
  last_status: ReportStatus | null;
}

export interface ReviewReport {
  id: string;
  repo_id: number;
  pr_number: number;
  commit_sha: string;
  status: ReportStatus;
  execution_time_ms: number | null;
  created_at: string;
  updated_at: string;
  repo_name: string;
  vulnerabilities: Vulnerability[];
  performance_issues: PerformanceIssue[];
  diff: string | null;
}

export interface ReviewReportDetail extends ReviewReport {
  generated_tests: string | null;
  diff: string | null;
}

export interface SecurityRule {
  id: number;
  rule_title: string;
  category: string;
  content: string;
  has_embedding: boolean;
  created_at: string | null;
}

export interface RagHit {
  id: number;
  rule_title: string;
  category: string;
  content: string;
  similarity: number;
}

export interface QueueMetrics {
  pr_queue_depth: number;
  pr_dlq_depth: number;
  active_sessions: number;
}

/** All lifecycle events emitted by the agent pipeline (matched exactly to ADK workers). */
export type PipelineEventType =
  | 'PR_QUEUED'
  | 'PR_DEQUEUED'
  | 'DIFF_FETCHED'
  | 'RAG_QUERY_START'
  | 'RAG_QUERY_END'
  | 'SECURITY_SCAN'
  | 'PERF_SCAN'
  | 'TEST_GEN'
  | 'COMMENTS_POSTED'
  | 'STATUS_UPDATED'
  | 'COMPLETED'
  | 'FAILED';

/** Message published on the `agent:events` channel and relayed over Socket.io. */
export interface AgentEvent {
  job_id: string;
  pr_id: number;
  github_repo_id: number;
  event: PipelineEventType;
  data?: unknown;
  timestamp: string;
}

/** Live per-PR pipeline state (Redis hash `agent:session:{pr_id}`). */
export interface AgentSession {
  status: ReportStatus | string;
  current_agent: string;
  progress_percent: string;
}

/** Agent service config summary — never exposes secrets. */
export interface SystemSettings {
  github_app_configured: boolean;
  github_app_id: string | null;
  gemini_configured: boolean;
  agent_status: string;
}
