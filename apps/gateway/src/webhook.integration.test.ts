
import crypto from 'node:crypto';
import request from 'supertest';
import { config } from './config';

jest.mock('pino', () => {
  const loggers: Array<
    Record<'info' | 'warn' | 'error', jest.Mock>
  > = [];
  const factory = jest.fn(() => {
    const logger = {
      info: jest.fn(),
      warn: jest.fn(),
      error: jest.fn(),
    };
    loggers.push(logger);
    return logger;
  });

  return { __esModule: true, default: factory, loggers };
});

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
  enqueueGitHubDelivery: jest.fn().mockResolvedValue('enqueued'),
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

const mockPino = jest.requireMock('pino') as {
  loggers: Array<Record<'info' | 'warn' | 'error', jest.Mock>>;
};
const app = createApp().app;

const SECRET = config.githubWebhookSecret || 'test-secret';

const DELIVERY_ID = '12345678-1234-4234-8234-123456789abc';

async function withWebhookProcessingTimeout<T>(
  timeoutMs: number,
  run: () => Promise<T>,
): Promise<T> {
  const originalTimeout = config.webhookProcessingTimeoutMs;
  Object.defineProperty(config, 'webhookProcessingTimeoutMs', {
    value: timeoutMs,
    configurable: true,
  });

  try {
    return await run();
  } finally {
    Object.defineProperty(config, 'webhookProcessingTimeoutMs', {
      value: originalTimeout,
      configurable: true,
    });
  }
}

async function withWebhookSecret<T>(
  secret: string,
  run: () => Promise<T>,
): Promise<T> {
  const originalSecret = config.githubWebhookSecret;
  Object.defineProperty(config, 'githubWebhookSecret', {
    value: secret,
    configurable: true,
  });

  try {
    return await run();
  } finally {
    Object.defineProperty(config, 'githubWebhookSecret', {
      value: originalSecret,
      configurable: true,
    });
  }
}

function sign(body: Buffer, secret = SECRET): string {
  return `sha256=${crypto
    .createHmac('sha256', secret)
    .update(body)
    .digest('hex')}`;
}

function containsSensitiveValue(
  value: unknown,
  sensitiveValue: string,
  seen = new WeakSet<object>(),
): boolean {
  if (typeof value === 'string') {
    return value.includes(sensitiveValue);
  }

  if (Buffer.isBuffer(value)) {
    return value.toString().includes(sensitiveValue);
  }

  if (value instanceof Error) {
    if (
      value.message.includes(sensitiveValue) ||
      value.stack?.includes(sensitiveValue)
    ) {
      return true;
    }
  }

  if (typeof value !== 'object' || value === null || seen.has(value)) {
    return false;
  }

  seen.add(value);
  return Object.values(value).some((nested) =>
    containsSensitiveValue(nested, sensitiveValue, seen),
  );
}

function getCapturedLogArguments(): unknown[][] {
  return mockPino.loggers.flatMap(({ info, warn, error }) => [
    ...info.mock.calls,
    ...warn.mock.calls,
    ...error.mock.calls,
  ]);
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
    (enqueueGitHubDelivery as jest.Mock).mockResolvedValue('enqueued');
    (publishAgentEvent as jest.Mock).mockResolvedValue(1);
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

    const [deliveryId, rawBody, job] =
      (enqueueGitHubDelivery as jest.Mock).mock.calls[0];

    expect(deliveryId).toBe(DELIVERY_ID);
    expect(rawBody).toEqual(body);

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
    expect(publishAgentEvent).not.toHaveBeenCalled();
  });

  it('returns 401 for a missing signature header', async () => {
    const body = Buffer.from(JSON.stringify(VALID_PAYLOAD));

    const res = await request(app)
      .post('/api/v1/webhooks/github')
      .set('X-GitHub-Event', 'pull_request')
      .set('X-GitHub-Delivery', DELIVERY_ID)
      .set('Content-Type', 'application/json')
      .send(body.toString());

    expect(res.status).toBe(401);
    expect(res.body).toEqual({ error: 'invalid_signature' });
    expect(enqueueGitHubDelivery).not.toHaveBeenCalled();
    expect(publishAgentEvent).not.toHaveBeenCalled();
  });

  it('verifies the exact raw JSON bytes, including whitespace and formatting', async () => {
    const prettyBody = Buffer.from(JSON.stringify(VALID_PAYLOAD, null, 2));
    const compactBody = Buffer.from(JSON.stringify(VALID_PAYLOAD));
    expect(JSON.parse(prettyBody.toString())).toEqual(
      JSON.parse(compactBody.toString()),
    );

    const accepted = await request(app)
      .post('/api/v1/webhooks/github')
      .set('X-Hub-Signature-256', sign(prettyBody))
      .set('X-GitHub-Event', 'pull_request')
      .set('X-GitHub-Delivery', DELIVERY_ID)
      .set('Content-Type', 'application/json')
      .send(prettyBody.toString());

    expect(accepted.status).toBe(202);
    expect(enqueueGitHubDelivery).toHaveBeenCalledTimes(1);

    (enqueueGitHubDelivery as jest.Mock).mockClear();
    (publishAgentEvent as jest.Mock).mockClear();

    const mismatchedSignature = await request(app)
      .post('/api/v1/webhooks/github')
      .set('X-Hub-Signature-256', sign(compactBody))
      .set('X-GitHub-Event', 'pull_request')
      .set('X-GitHub-Delivery', '22345678-1234-4234-8234-123456789abc')
      .set('Content-Type', 'application/json')
      .send(prettyBody.toString());

    expect(mismatchedSignature.status).toBe(401);
    expect(enqueueGitHubDelivery).not.toHaveBeenCalled();
    expect(publishAgentEvent).not.toHaveBeenCalled();
  });

  it.each([
    ['missing', undefined],
    ['empty', ''],
    ['whitespace-only', '   '],
  ])('rejects a %s event header after verifying the signature', async (_label, event) => {
    const body = Buffer.from(JSON.stringify(VALID_PAYLOAD));
    const webhook = request(app)
      .post('/api/v1/webhooks/github')
      .set('X-Hub-Signature-256', sign(body))
      .set('X-GitHub-Delivery', DELIVERY_ID)
      .set('Content-Type', 'application/json');

    if (event !== undefined) {
      webhook.set('X-GitHub-Event', event);
    }

    const res = await webhook.send(body.toString());

    expect(res.status).toBe(400);
    expect(res.body.error).toBe('invalid_event');
    expect(enqueueGitHubDelivery).not.toHaveBeenCalled();
    expect(publishAgentEvent).not.toHaveBeenCalled();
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
    (enqueueGitHubDelivery as jest.Mock).mockResolvedValueOnce(
      'duplicate_delivery',
    );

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

  it('returns 409 and does not publish an event for a raw-body replay', async () => {
    (enqueueGitHubDelivery as jest.Mock).mockResolvedValueOnce(
      'replay_detected',
    );
    const body = Buffer.from(JSON.stringify(VALID_PAYLOAD));

    const res = await request(app)
      .post('/api/v1/webhooks/github')
      .set('X-Hub-Signature-256', sign(body))
      .set('X-GitHub-Event', 'pull_request')
      .set('X-GitHub-Delivery', DELIVERY_ID)
      .set('Content-Type', 'application/json')
      .send(body.toString());

    expect(res.status).toBe(409);
    expect(res.body.error).toBe('replay_detected');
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

  it('rejects bodies over 1 MB without enqueueing or publishing', async () => {
    const body = Buffer.from(
      JSON.stringify({
        ...VALID_PAYLOAD,
        padding: 'x'.repeat(1024 * 1024),
      }),
    );

    const res = await request(app)
      .post('/api/v1/webhooks/github')
      .set('X-Hub-Signature-256', sign(body))
      .set('X-GitHub-Event', 'pull_request')
      .set('X-GitHub-Delivery', DELIVERY_ID)
      .set('Content-Type', 'application/json')
      .send(body.toString());

    expect(res.status).toBe(413);
    expect(res.body).toEqual({ error: 'payload_too_large' });
    expect(enqueueGitHubDelivery).not.toHaveBeenCalled();
    expect(publishAgentEvent).not.toHaveBeenCalled();
  });

  it('does not log or return webhook secrets, signatures, or raw request bodies', async () => {
    const secret = 'webhook-redaction-secret-marker';
    const bodyMarker = 'webhook-redaction-body-marker';
    const smallBody = Buffer.from(
      JSON.stringify({ ...VALID_PAYLOAD, marker: bodyMarker }),
    );
    const validSignature = sign(smallBody, secret);
    const invalidSignature = `${validSignature.slice(0, -1)}${
      validSignature.endsWith('0') ? '1' : '0'
    }`;

    await withWebhookSecret(secret, async () => {
      const invalidSignatureResponse = await request(app)
        .post('/api/v1/webhooks/github')
        .set('X-Hub-Signature-256', invalidSignature)
        .set('X-GitHub-Event', 'pull_request')
        .set('X-GitHub-Delivery', DELIVERY_ID)
        .set('Content-Type', 'application/json')
        .send(smallBody.toString());

      expect(invalidSignatureResponse.status).toBe(401);

      const largeBody = Buffer.from(
        JSON.stringify({
          ...VALID_PAYLOAD,
          marker: bodyMarker,
          padding: 'x'.repeat(1024 * 1024),
        }),
      );
      const largeSignature = sign(largeBody, secret);
      const oversizedResponse = await request(app)
        .post('/api/v1/webhooks/github')
        .set('X-Hub-Signature-256', largeSignature)
        .set('X-GitHub-Event', 'pull_request')
        .set('X-GitHub-Delivery', '32345678-1234-4234-8234-123456789abc')
        .set('Content-Type', 'application/json')
        .send(largeBody.toString());

      expect(oversizedResponse.status).toBe(413);

      const logs = getCapturedLogArguments();
      const responses = [
        invalidSignatureResponse.body,
        oversizedResponse.body,
      ];

      for (const sensitiveValue of [
        secret,
        invalidSignature,
        largeSignature,
        bodyMarker,
      ]) {
        expect(
          logs.some((args) =>
            containsSensitiveValue(args, sensitiveValue),
          ),
        ).toBe(false);
        expect(
          responses.some((response) =>
            containsSensitiveValue(response, sensitiveValue),
          ),
        ).toBe(false);
      }

      expect(enqueueGitHubDelivery).not.toHaveBeenCalled();
      expect(publishAgentEvent).not.toHaveBeenCalled();
    });
  });

  it('times out a stalled enqueue and does not publish if it later resolves', async () => {
    let completeEnqueue!: (result: 'enqueued') => void;
    (enqueueGitHubDelivery as jest.Mock).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          completeEnqueue = resolve;
        }),
    );

    await withWebhookProcessingTimeout(100, async () => {
      const body = Buffer.from(JSON.stringify(VALID_PAYLOAD));
      const startedAt = Date.now();
      const res = await request(app)
        .post('/api/v1/webhooks/github')
        .set('X-Hub-Signature-256', sign(body))
        .set('X-GitHub-Event', 'pull_request')
        .set('X-GitHub-Delivery', DELIVERY_ID)
        .set('Content-Type', 'application/json')
        .send(body.toString());

      expect(Date.now() - startedAt).toBeLessThan(500);
      expect(res.status).toBe(504);
      expect(res.body).toEqual({ error: 'webhook_timeout' });
      expect(enqueueGitHubDelivery).toHaveBeenCalledTimes(1);
      expect(publishAgentEvent).not.toHaveBeenCalled();

      completeEnqueue('enqueued');
      await new Promise<void>((resolve) => setImmediate(resolve));

      expect(enqueueGitHubDelivery).toHaveBeenCalledTimes(1);
      expect(publishAgentEvent).not.toHaveBeenCalled();
    });
  });

  it('times out a stalled publish without retrying the enqueue', async () => {
    let completePublish!: (subscribers: number) => void;
    (publishAgentEvent as jest.Mock).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          completePublish = resolve;
        }),
    );

    await withWebhookProcessingTimeout(100, async () => {
      const body = Buffer.from(JSON.stringify(VALID_PAYLOAD));
      const startedAt = Date.now();
      const res = await request(app)
        .post('/api/v1/webhooks/github')
        .set('X-Hub-Signature-256', sign(body))
        .set('X-GitHub-Event', 'pull_request')
        .set('X-GitHub-Delivery', DELIVERY_ID)
        .set('Content-Type', 'application/json')
        .send(body.toString());

      expect(Date.now() - startedAt).toBeLessThan(500);
      expect(res.status).toBe(504);
      expect(res.body).toEqual({ error: 'webhook_timeout' });
      expect(enqueueGitHubDelivery).toHaveBeenCalledTimes(1);
      expect(publishAgentEvent).toHaveBeenCalledTimes(1);

      completePublish(1);
      await new Promise<void>((resolve) => setImmediate(resolve));

      expect(enqueueGitHubDelivery).toHaveBeenCalledTimes(1);
    });
  });
});
