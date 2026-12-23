/**
 * Server-side API client for the dashboard.
 *
 * These functions are safe to call from Server Components and route handlers:
 * they hit the backend services directly (no CORS concerns server-side).
 * Client-side mutation (rules editor, RAG tester) goes through the route-handler
 * proxy at `/api/proxy/*` to avoid browser CORS.
 */
import { serverConfig } from './config';
import { SESSION_COOKIE_NAME } from './auth';
import { cookies } from 'next/headers';
import type {
  QueueMetrics,
  RagHit,
  Repository,
  ReviewReport,
  ReviewReportDetail,
  SecurityRule,
  SystemSettings,
} from './types';

async function agent<T>(path: string, init?: RequestInit): Promise<T> {
  const sessionToken = (await cookies()).get(SESSION_COOKIE_NAME)?.value;
  const headers = new Headers(init?.headers);
  if (sessionToken) {
    headers.set('Cookie', `${SESSION_COOKIE_NAME}=${sessionToken}`);
  }

  const res = await fetch(`${serverConfig.agentServiceUrl}${path}`, {
    ...init,
    headers,
    cache: 'no-store',
  });
  if (!res.ok) {
    throw new Error(`agent-service ${path} -> ${res.status}`);
  }
  return (await res.json()) as T;
}

export async function getQueueMetrics(): Promise<QueueMetrics> {
  return agent<QueueMetrics>('/api/v1/metrics');
}

export async function listReports(): Promise<ReviewReport[]> {
  return agent<ReviewReport[]>('/api/v1/reports?limit=50');
}

export async function getReport(id: string): Promise<ReviewReportDetail> {
  return agent<ReviewReportDetail>(`/api/v1/reports/${id}`);
}

export async function listRepositories(): Promise<Repository[]> {
  return agent<Repository[]>('/api/v1/repositories');
}

export async function listRules(): Promise<SecurityRule[]> {
  return agent<SecurityRule[]>('/api/v1/rules?limit=200');
}

export async function searchRag(query: string, limit = 5): Promise<RagHit[]> {
  return agent<RagHit[]>('/api/v1/rag/search', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ query, limit }),
  });
}

export async function getSettings(): Promise<SystemSettings> {
  return agent<SystemSettings>('/api/v1/settings');
}
