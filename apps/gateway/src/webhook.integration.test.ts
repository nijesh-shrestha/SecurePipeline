
import crypto from 'node:crypto';
import request from 'supertest';
import { config } from './config';

// Mock the Redis-backed queue so integration tests don't need Redis.
jest.mock('./queue', () => ({
  KEYS: {
    prQueue: 'pr:queue',
    prDlq: 'pr:dlq',
    eventsChannel: 'agent:events',
    agentSession: (prId: number) => `agent:session:${prId}`,
    diffCache: (sha: string) => `cache:diff:${sha}`,
    AGENT_SESSION_TTL_SECONDS: 7200,
    DIFF_CACHE_TTL_SECONDS: 86400,
  },
  enqueuePrJob: jest.fn().mockResolvedValue(undefined),
  enqueueGitHubDelivery: jest.fn().mockResolvedValue(true),
  popPrJob: jest.fn(),
  setAgentSession: jest.fn(),
  publishAgentEvent: jest.fn().mockResolvedValue(1),
  subscribeAgentEvents: jest.fn().mockResolvedValue(async () => {}),
}));

// Mock Redis module used by health and socket.
jest.mock('./redis', () => ({
  redis: {
    connect: jest.fn(),
    ping: jest.fn().mockResolvedValue('PONG'),
  },
}));

// Mock socket initialization.
jest.mock('./socket', () => ({
  initSocketServer: () => ({
    on: jest.fn(),
    use: jest.fn(),
    to: () => ({ emit: jest.fn() }),
  }),
}));

import {
  enqueueGitHubDelivery,
  publishAgentEvent,
} from './queue';
import { createApp } from './app';

const app = createApp().app;

const SECRET = config.githubWebhookSecret || 'test-secret';

const DELIVERY_ID = '12345678-1234-4234-8234-123456789abc';

function sign(body: Buffer): string {
  return `sha256=${crypto
    .createHmac('sha256', SECRET)
    .update(body)
    .digest('hex')}`;
}

const VALID_PAYLOAD = {
  action: 'opened',
  number: 42,
  pull_request: {
    number: 42,
    head: { sha: 'a1b2c3d4' },
    diff_url: 'https://github.com/org/repo/pull/42.diff',
  },
  repository: {
    id: 987654321,
    full_name: 'org/repo',
  },
};

describe('POST /api/v1/webhooks/github', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    (enqueueGitHubDelivery as jest.Mock).mockResolvedValue(true);
  });

  it('returns 202 and enqueues a job for a valid signed webhook', async () => {
    const body = Buffer.from(JSON.stringify(VALID_PAYLOAD));

    const res = await request(app)
      .post('/api/v1/webhooks/github')
      .set('X-Hub-Signature-256', sign(body))
      .set('X-GitHub-Event', 'pull_request')
      .set('X-GitHub-Delivery', DELIVERY_ID)
      .set('Content-Type', 'application/json')
      .send(body.toString());

    expect(res.status).toBe(202);
    expect(res.body.status).toBe('accepted');
    expect(res.body.job_id).toBeTruthy();
    expect(res.body.pr_number).toBe(42);

    expect(enqueueGitHubDelivery).toHaveBeenCalledTimes(1);

    const [deliveryId, job] =
      (enqueueGitHubDelivery as jest.Mock).mock.calls[0];

    expect(deliveryId).toBe(DELIVERY_ID);

    expect(job).toMatchObject({
      github_repo_id: 987654321,
      pr_number: 42,
      commit_sha: 'a1b2c3d4',
      diff_url: 'https://github.com/org/repo/pull/42.diff',
      repo_name: 'org/repo',
    });

    expect(job.enqueued_at).toBeTruthy();

    // The gateway publishes PR_QUEUED after successful enqueueing.
    expect(publishAgentEvent).toHaveBeenCalledTimes(1);

    const [event] =
      (publishAgentEvent as jest.Mock).mock.calls[0];

    expect(event).toMatchObject({
      event: 'PR_QUEUED',
      pr_id: 42,
      job_id: res.body.job_id,
    });

    expect(event.timestamp).toBeTruthy();
  });

  it('returns 401 for an invalid signature', async () => {
    const body = Buffer.from(JSON.stringify(VALID_PAYLOAD));

    const res = await request(app)
      .post('/api/v1/webhooks/github')
      .set('X-Hub-Signature-256', 'sha256=deadbeef')
      .set('X-GitHub-Event', 'pull_request')
      .set('X-GitHub-Delivery', DELIVERY_ID)
      .set('Content-Type', 'application/json')
      .send(body.toString());

    expect(res.status).toBe(401);
    expect(enqueueGitHubDelivery).not.toHaveBeenCalled();
  });

  it('returns 400 for a payload missing required fields', async () => {
    const body = Buffer.from(
      JSON.stringify({ action: 'opened' }),
    );

    const res = await request(app)
      .post('/api/v1/webhooks/github')
      .set('X-Hub-Signature-256', sign(body))
      .set('X-GitHub-Event', 'pull_request')
      .set('X-GitHub-Delivery', DELIVERY_ID)
      .set('Content-Type', 'application/json')
      .send(body.toString());

    expect(res.status).toBe(400);
    expect(res.body.error).toBe('invalid_payload');
    expect(enqueueGitHubDelivery).not.toHaveBeenCalled();
  });

  it('ignores non-pull_request events', async () => {
    const body = Buffer.from(JSON.stringify(VALID_PAYLOAD));

    const res = await request(app)
      .post('/api/v1/webhooks/github')
      .set('X-Hub-Signature-256', sign(body))
      .set('X-GitHub-Event', 'push')
      .set('Content-Type', 'application/json')
      .send(body.toString());

    expect(res.status).toBe(200);
    expect(res.body.status).toBe('ignored');
    expect(enqueueGitHubDelivery).not.toHaveBeenCalled();
  });

  it('returns 200 and skips enqueueing for a duplicate delivery', async () => {
    (enqueueGitHubDelivery as jest.Mock).mockResolvedValueOnce(false);

    const body = Buffer.from(JSON.stringify(VALID_PAYLOAD));

    const res = await request(app)
      .post('/api/v1/webhooks/github')
      .set('X-Hub-Signature-256', sign(body))
      .set('X-GitHub-Event', 'pull_request')
      .set('X-GitHub-Delivery', DELIVERY_ID)
      .set('Content-Type', 'application/json')
      .send(body.toString());

    expect(res.status).toBe(200);
    expect(res.body.status).toBe('duplicate');
    expect(enqueueGitHubDelivery).toHaveBeenCalledTimes(1);
    expect(publishAgentEvent).not.toHaveBeenCalled();
  });

  it('rejects a missing delivery ID', async () => {
    const body = Buffer.from(JSON.stringify(VALID_PAYLOAD));

    const res = await request(app)
      .post('/api/v1/webhooks/github')
      .set('X-Hub-Signature-256', sign(body))
      .set('X-GitHub-Event', 'pull_request')
      .set('Content-Type', 'application/json')
      .send(body.toString());

    expect(res.status).toBe(400);
    expect(res.body.error).toBe('invalid_delivery_id');
    expect(enqueueGitHubDelivery).not.toHaveBeenCalled();
  });

  it('rejects a malformed delivery ID', async () => {
    const body = Buffer.from(JSON.stringify(VALID_PAYLOAD));

    const res = await request(app)
      .post('/api/v1/webhooks/github')
      .set('X-Hub-Signature-256', sign(body))
      .set('X-GitHub-Event', 'pull_request')
      .set('X-GitHub-Delivery', 'invalid-delivery-id')
      .set('Content-Type', 'application/json')
      .send(body.toString());

    expect(res.status).toBe(400);
    expect(res.body.error).toBe('invalid_delivery_id');
    expect(enqueueGitHubDelivery).not.toHaveBeenCalled();
  });

  it('returns 500 when Redis enqueueing fails', async () => {
    (enqueueGitHubDelivery as jest.Mock).mockRejectedValueOnce(
      new Error('Redis unavailable'),
    );

    const body = Buffer.from(JSON.stringify(VALID_PAYLOAD));

    const res = await request(app)
      .post('/api/v1/webhooks/github')
      .set('X-Hub-Signature-256', sign(body))
      .set('X-GitHub-Event', 'pull_request')
      .set('X-GitHub-Delivery', DELIVERY_ID)
      .set('Content-Type', 'application/json')
      .send(body.toString());

    expect(res.status).toBe(500);
    expect(res.body.error).toBe('enqueue_failed');
    expect(publishAgentEvent).not.toHaveBeenCalled();
  });
});
