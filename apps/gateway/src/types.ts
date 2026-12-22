/**
 * Shared domain types mirroring the contracts in
 * `Database_Schema_and_Data_Model.md` §3 and §4.
 */
// Express request augmentations: tracing + raw body capture.
declare global {
  // Express's ambient declaration requires namespace merging for Request.
  // eslint-disable-next-line @typescript-eslint/no-namespace
  namespace Express {
    interface Request {
      trace_id?: string;
      /** Original request body bytes, captured by express.json() verify. */
      rawBody?: Buffer;
    }
  }
}

/** All lifecycle events emitted by the agent pipeline (matched exactly to the ADK workers). */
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

/** Job payload enqueued on the `pr:queue` Redis list (DB spec §3.A). */
export interface PrJob {
  job_id: string;
  github_repo_id: number;
  pr_number: number;
  commit_sha: string;
  diff_url: string;
  enqueued_at: string;
  repo_name: string;
}

/** Message shape published on the `agent:events` Pub/Sub channel (Tech Spec §5.3). */
export interface AgentEvent {
  job_id: string;
  pr_id: number;
  github_repo_id: number; // Add this
  event: PipelineEventType;
  data?: unknown;
  timestamp: string;
}

/** GitHub pull_request webhook payload — fields the gateway extracts. */
export interface GitHubPullRequestWebhook {
  action?: string;
  repository?: { id?: number; full_name?: string };
  pull_request?: {
    number?: number;
    head?: { sha?: string };
    diff_url?: string;
  };
}

export {};