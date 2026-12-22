
/**
 * GitHub webhook handler — M3.2
 *
 * Verifies HMAC SHA-256 signature, validates the payload shape with Zod,
 * and atomically deduplicates and enqueues jobs onto Redis `pr:queue`.
 *
 * Source of truth: API_and_Third_Party_Integration_List.md §2.1,
 *                  Tech_Stack_and_Architecture_Spec.md §5.1.
 */
import crypto from 'node:crypto';
import { Router, type Request, type Response } from 'express';
import pino from 'pino';
import { z } from 'zod';
import { config } from './config';
import { enqueueGitHubDelivery, publishAgentEvent } from './queue';
import type { GitHubPullRequestWebhook, PrJob } from './types';

const logger = pino({ name: 'webhook' });

class WebhookProcessingTimeoutError extends Error {}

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

export function verifyGitHubSignature(
  payload: Buffer,
  signature: string | undefined,
  secret: string,
): boolean {
  if (!signature || !secret) return false;

  const match = /^sha256=([a-fA-F0-9]{64})$/.exec(signature);
  if (!match) return false;

  const expected = crypto
    .createHmac('sha256', secret)
    .update(payload)
    .digest();

  const received = Buffer.from(match[1], 'hex');

  return crypto.timingSafeEqual(expected, received);
}

export const webhookRouter = Router();

webhookRouter.post(
  '/api/v1/webhooks/github',
  (req: Request, res: Response) => {
    const traceId = req.trace_id ?? 'unknown';

    // Always verify the original request bytes.
    const rawBody = req.rawBody;

    if (!Buffer.isBuffer(rawBody)) {
      logger.warn({ trace_id: traceId }, 'webhook_raw_body_missing');
      res.status(400).json({ error: 'raw_body_missing' });
      return;
    }

    const signature = req.headers['x-hub-signature-256'] as string | undefined;
    const githubEvent = req.headers['x-github-event'] as string | undefined;

    if (
      !verifyGitHubSignature(
        rawBody,
        signature,
        config.githubWebhookSecret,
      )
    ) {
      logger.warn({ trace_id: traceId }, 'webhook_signature_invalid');
      res.status(401).json({ error: 'invalid_signature' });
      return;
    }

    if (!githubEvent || githubEvent.trim().length === 0) {
      logger.warn({ trace_id: traceId }, 'webhook_event_header_invalid');
      res.status(400).json({ error: 'invalid_event' });
      return;
    }

    if (githubEvent !== 'pull_request') {
      logger.info(
        { trace_id: traceId, event: githubEvent },
        'webhook_ignored_non_pr_event',
      );
      res.status(200).json({
        status: 'ignored',
        reason: 'not_a_pull_request',
      });
      return;
    }

    // Validate GitHub's delivery ID to prevent malformed Redis keys.
    const deliveryId = req.get('X-GitHub-Delivery');

    if (
      !deliveryId ||
      !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(
        deliveryId,
      )
    ) {
      logger.warn(
        { trace_id: traceId },
        'webhook_delivery_id_invalid',
      );
      res.status(400).json({ error: 'invalid_delivery_id' });
      return;
    }

    const parsed = WebhookPayloadSchema.safeParse(req.body);

    if (!parsed.success) {
      logger.warn(
        { trace_id: traceId, errors: parsed.error.flatten() },
        'webhook_payload_invalid',
      );
      res.status(400).json({
        error: 'invalid_payload',
        details: parsed.error.flatten(),
      });
      return;
    }

    const payload = parsed.data as GitHubPullRequestWebhook & {
      action: string;
      repository: { id: number; full_name: string };
      pull_request: {
        number: number;
        head: { sha: string };
        diff_url: string;
      };
    };

    const relevantActions = new Set([
      'opened',
      'synchronize',
      'reopened',
    ]);

    if (!relevantActions.has(payload.action)) {
      logger.info(
        { trace_id: traceId, action: payload.action },
        'webhook_ignored_action',
      );
      res.status(200).json({
        status: 'ignored',
        reason: `action_${payload.action}`,
      });
      return;
    }

    // Build and enqueue job.
    const job: PrJob = {
      job_id: `job_${Date.now()}_${payload.pull_request.number}`,
      github_repo_id: payload.repository.id,
      pr_number: payload.pull_request.number,
      commit_sha: payload.pull_request.head.sha,
      diff_url: payload.pull_request.diff_url,
      enqueued_at: new Date().toISOString(),
      repo_name: payload.repository.full_name,
    };

    const deadlineAt = Date.now() + config.webhookProcessingTimeoutMs;
    let deadlineExpired = false;
    let timeoutTimer: ReturnType<typeof setTimeout> | undefined;

    // A sent Redis command may settle late; do not let it advance the pipeline.
    const assertWithinDeadline = () => {
      if (deadlineExpired || Date.now() >= deadlineAt) {
        deadlineExpired = true;
        throw new WebhookProcessingTimeoutError();
      }
    };

    const timeoutPromise = new Promise<never>((_resolve, reject) => {
      timeoutTimer = setTimeout(() => {
        deadlineExpired = true;
        reject(new WebhookProcessingTimeoutError());
      }, config.webhookProcessingTimeoutMs);
    });

    const processDelivery = async () => {
      const enqueueResult = await enqueueGitHubDelivery(deliveryId, rawBody, job);
      assertWithinDeadline();

      if (enqueueResult !== 'enqueued') {
        if (enqueueResult === 'replay_detected') {
          logger.warn(
            { trace_id: traceId, delivery_id: deliveryId },
            'webhook_replay_detected',
          );
          res.status(409).json({ error: 'replay_detected' });
          return;
        }

        // Duplicate delivery: acknowledge it without processing again.
        logger.info(
          {
            trace_id: traceId,
            delivery_id: deliveryId,
          },
          'webhook_duplicate_delivery',
        );

        res.status(200).json({ status: 'duplicate' });
        return;
      }

      logger.info(
        {
          trace_id: traceId,
          job_id: job.job_id,
          pr: payload.pull_request.number,
        },
        'webhook_job_enqueued',
      );

      const event = {
        job_id: job.job_id,
        pr_id: payload.pull_request.number,
        github_repo_id: payload.repository.id,
        event: 'PR_QUEUED',
        timestamp: new Date().toISOString(),
      } as const;

      try {
        await publishAgentEvent(event);
      } catch {
        assertWithinDeadline();
        logger.error(
          { trace_id: traceId },
          'webhook_publish_event_failed',
        );
      }

      assertWithinDeadline();
      res.status(202).json({
        status: 'accepted',
        job_id: job.job_id,
        pr_number: payload.pull_request.number,
      });
    };

    void Promise.race([processDelivery(), timeoutPromise])
      .catch((err: unknown) => {
        if (deadlineExpired || err instanceof WebhookProcessingTimeoutError) {
          logger.warn({ trace_id: traceId }, 'webhook_processing_timeout');
          if (!res.headersSent) {
            res.status(504).json({ error: 'webhook_timeout' });
          }
          return;
        }

        logger.error({ trace_id: traceId }, 'webhook_processing_failed');
        if (!res.headersSent) {
          res.status(500).json({ error: 'enqueue_failed' });
        }
      })
      .finally(() => {
        if (timeoutTimer) clearTimeout(timeoutTimer);
      });
  },
);
