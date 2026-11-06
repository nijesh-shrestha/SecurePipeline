/**
 * GitHub webhook handler — M3.2
 *
 * Verifies HMAC SHA-256 signature, validates the payload shape with Zod,
 * and enqueues a job onto Redis `pr:queue`.
 *
 * Source of truth: API_and_Third_Party_Integration_List.md §2.1,
 *                  Tech_Stack_and_Architecture_Spec.md §5.1.
 */
import crypto from 'node:crypto';
import { Router, type Request, type Response } from 'express';
import pino from 'pino';
import { z } from 'zod';
import { config } from './config';
import { enqueuePrJob, publishAgentEvent } from './queue';
import type { GitHubPullRequestWebhook, PrJob } from './types';

const logger = pino({ name: 'webhook' });

// ---------------------------------------------------------------------------
// Zod schema — validates the fields we extract from the webhook payload.
// We accept the full GitHub payload but only assert the presence of fields
// we actually use. Extra fields pass through (permissive upstream).
// ---------------------------------------------------------------------------
const WebhookPayloadSchema = z.object({
  action: z.string(),
  repository: z.object({
    id: z.number(),
    full_name: z.string(),
  }),
  pull_request: z.object({
    number: z.number(),
    head: z.object({ sha: z.string() }),
    diff_url: z.string(),
  }),
});

// ---------------------------------------------------------------------------
// HMAC verification — timing-safe comparison per API spec §2.1
// ---------------------------------------------------------------------------
export function verifyGitHubSignature(
  payload: Buffer,
  signature: string | undefined,
  secret: string,
): boolean {
  if (!signature) return false;

  const hmac = crypto.createHmac('sha256', secret);
  const digest = `sha256=${hmac.update(payload).digest('hex')}`;

  // Both sides must be Buffers of equal length for timingSafeEqual.
  try {
    return crypto.timingSafeEqual(Buffer.from(digest), Buffer.from(signature));
  } catch {
    return false;
  }
}

// ---------------------------------------------------------------------------
// Router
// ---------------------------------------------------------------------------
export const webhookRouter = Router();

webhookRouter.post(
  '/api/v1/webhooks/github',
  // Use raw body parser so we have the exact bytes for HMAC verification.
  // express.json() is NOT mounted before this route for this path.
  (req: Request, res: Response) => {
    const traceId = req.trace_id ?? 'unknown';

    // Raw body captured by express.json() verify callback in app.ts — the
    // exact bytes GitHub signed. Falls back to re-serialization if missing.
    const rawBody: Buffer = req.rawBody ?? Buffer.from(JSON.stringify(req.body));
    const signature = req.headers['x-hub-signature-256'] as string | undefined;
    const githubEvent = req.headers['x-github-event'] as string | undefined;

    // --- Signature verification ---
    if (!verifyGitHubSignature(Buffer.from(rawBody), signature, config.githubWebhookSecret)) {
      logger.warn({ trace_id: traceId }, 'webhook_signature_invalid');
      res.status(401).json({ error: 'invalid_signature' });
      return;
    }

    // --- Event type gate ---
    if (githubEvent !== 'pull_request') {
      logger.info({ trace_id: traceId, event: githubEvent }, 'webhook_ignored_non_pr_event');
      res.status(200).json({ status: 'ignored', reason: 'not_a_pull_request' });
      return;
    }

    // --- Zod validation ---
    const parsed = WebhookPayloadSchema.safeParse(req.body);
    if (!parsed.success) {
      logger.warn(
        { trace_id: traceId, errors: parsed.error.flatten() },
        'webhook_payload_invalid',
      );
      res.status(400).json({ error: 'invalid_payload', details: parsed.error.flatten() });
      return;
    }

    const payload = parsed.data as GitHubPullRequestWebhook & {
      action: string;
      repository: { id: number; full_name: string };
      pull_request: { number: number; head: { sha: string }; diff_url: string };
    };

    // --- Only process opened / synchronize / reopened ---
    const relevantActions = new Set(['opened', 'synchronize', 'reopened']);
    if (!relevantActions.has(payload.action)) {
      logger.info(
        { trace_id: traceId, action: payload.action },
        'webhook_ignored_action',
      );
      res.status(200).json({ status: 'ignored', reason: `action_${payload.action}` });
      return;
    }

    // --- Build and enqueue job ---
    const job: PrJob = {
      job_id: `job_${Date.now()}_${payload.pull_request.number}`,
      github_repo_id: payload.repository.id,
      pr_number: payload.pull_request.number,
      commit_sha: payload.pull_request.head.sha,
      diff_url: payload.pull_request.diff_url,
      enqueued_at: new Date().toISOString(),
      repo_name: payload.repository.full_name,
    };

    enqueuePrJob(job)
      .then(async () => {
        logger.info(
          { trace_id: traceId, job_id: job.job_id, pr: payload.pull_request.number },
          'webhook_job_enqueued',
        );

        // Emit PR_QUEUED so the dashboard timeline starts at enqueue time,
        // matching the event contract (PROJECT_PLAN.md M3.6 / event schema).
        const event = {
          job_id: job.job_id,
          pr_id: payload.pull_request.number,
          event: 'PR_QUEUED',
          timestamp: new Date().toISOString(),
        } as const;
        try {
          await publishAgentEvent(event);
        } catch (err) {
          logger.error({ trace_id: traceId, err }, 'webhook_publish_event_failed');
        }

        res.status(202).json({
          status: 'accepted',
          job_id: job.job_id,
          pr_number: payload.pull_request.number,
        });
      })
      .catch((err) => {
        logger.error({ trace_id: traceId, err }, 'webhook_enqueue_failed');
        res.status(500).json({ error: 'enqueue_failed' });
      });
  },
);
