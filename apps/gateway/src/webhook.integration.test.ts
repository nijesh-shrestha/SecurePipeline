import crypto from 'node:crypto';
import request from 'supertest';
import { config } from './config';

// Mock the Redis-backed queue so the integration test doesn't need Redis.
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
  popPrJob: jest.fn(),
  setAgentSession: jest.fn(),
  publishAgentEvent: jest.fn(),
  subscribeAgentEvents: jest.fn().mockResolvedValue(async () => {}),
}));

// Mock redis module used by health + socket.
jest.mock('./redis', () => ({
  redis: { connect: jest.fn(), ping: jest.fn().mockResolvedValue('PONG') },
}));

// Mock socket init to avoid engine machinery in tests.
jest.mock('./socket', () => ({
  initSocketServer: () => ({ on: jest.fn(), use: jest.fn(), to: () => ({ emit: jest.fn() }) }),
}));

import { enqueuePrJob, publishAgentEvent } from './queue';
import { createApp } from './app';

const app = createApp().app;

const SECRET = config.githubWebhookSecret || 'test-secret';

function sign(body: Buffer): string {
  return `sha256=${crypto.createHmac('sha256', SECRET).update(body).digest('hex')}`;
}

const VALID_PAYLOAD = {
  action: 'opened',
  number: 42,
  pull_request: {
    number: 42,
    head: { sha: 'a1b2c3d4' },
    diff_url: 'https://github.com/org/repo/pull/42.diff',
  },
  repository: { id: 987654321, full_name: 'org/repo' },
};

describe('POST /api/v1/webhooks/github', () => {
  beforeEach(() => jest.clearAllMocks());

  it('returns 202 and enqueues a job for a valid, signed webhook', async () => {
    const body = Buffer.from(JSON.stringify(VALID_PAYLOAD));
    const res = await request(app)
      .post('/api/v1/webhooks/github')
      .set('X-Hub-Signature-256', sign(body))
      .set('X-GitHub-Event', 'pull_request').set('Content-Type', 'application/json')
      .send(body.toString());

    expect(res.status).toBe(202);
    expect(res.body.job_id).toBeTruthy();
    expect(res.body.pr_number).toBe(42);
    expect(enqueuePrJob).toHaveBeenCalledTimes(1);
    const [job] = (enqueuePrJob as jest.Mock).mock.calls[0];
    expect(job).toMatchObject({
      github_repo_id: 987654321,
      pr_number: 42,
      commit_sha: 'a1b2c3d4',
      diff_url: 'https://github.com/org/repo/pull/42.diff',
    });
    expect(job.enqueued_at).toBeTruthy();

    // The gateway must publish PR_QUEUED so the dashboard timeline starts at
    // enqueue time (PROJECT_PLAN.md M3.6).
    expect(publishAgentEvent).toHaveBeenCalledTimes(1);
    const [event] = (publishAgentEvent as jest.Mock).mock.calls[0];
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
      .set('X-GitHub-Event', 'pull_request').set('Content-Type', 'application/json')
      .send(body.toString());
    expect(res.status).toBe(401);
    expect(enqueuePrJob).not.toHaveBeenCalled();
  });

  it('returns 400 for a payload missing required fields', async () => {
    const body = Buffer.from(JSON.stringify({ action: 'opened' }));
    const res = await request(app)
      .post('/api/v1/webhooks/github')
      .set('X-Hub-Signature-256', sign(body))
      .set('X-GitHub-Event', 'pull_request').set('Content-Type', 'application/json')
      .send(body.toString());
    expect(res.status).toBe(400);
    expect(enqueuePrJob).not.toHaveBeenCalled();
  });

  it('ignores non-pull_request events', async () => {
    const body = Buffer.from(JSON.stringify(VALID_PAYLOAD));
    const res = await request(app)
      .post('/api/v1/webhooks/github')
      .set('X-Hub-Signature-256', sign(body))
      .set('X-GitHub-Event', 'push').set('Content-Type', 'application/json')
      .send(body.toString());
    expect(res.status).toBe(200);
    expect(enqueuePrJob).not.toHaveBeenCalled();
  });
});
