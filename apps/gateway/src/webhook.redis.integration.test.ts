import crypto from 'node:crypto';
import { spawn, type ChildProcess } from 'node:child_process';
import { resolve } from 'node:path';
import Redis from 'ioredis';
import request from 'supertest';

jest.mock('./socket', () => ({
  initSocketServer: jest.fn(() => ({})),
}));

const SECRET = 'redis-webhook-integration-secret';
const originalEnvironment = {
  redisCommandTimeout: process.env.GATEWAY_REDIS_COMMAND_TIMEOUT_MS,
  webhookProcessingTimeout: process.env.GITHUB_WEBHOOK_PROCESSING_TIMEOUT_MS,
  webhookSecret: process.env.GITHUB_WEBHOOK_SECRET,
};

let app: ReturnType<typeof import('./app').createApp>['app'];
let gatewayRedis: typeof import('./redis').redis;
let queue: typeof import('./queue');
let admin: Redis;
let subscriber: Redis;
let receivedEvents: string[] = [];

interface GatewayInstance {
  child: ChildProcess;
  url: string;
}

function sign(body: Buffer): string {
  return `sha256=${crypto
    .createHmac('sha256', SECRET)
    .update(body)
    .digest('hex')}`;
}

function makeBody(commitSha: string): Buffer {
  return Buffer.from(
    JSON.stringify({
      action: 'opened',
      repository: {
        id: 987654321,
        full_name: 'org/repo',
      },
      pull_request: {
        number: 42,
        head: { sha: commitSha },
        diff_url: 'https://github.com/org/repo/pull/42.diff',
      },
    }),
  );
}

function sendWebhook(body: Buffer, deliveryId: string) {
  return request(app)
    .post('/api/v1/webhooks/github')
    .set('X-Hub-Signature-256', sign(body))
    .set('X-GitHub-Event', 'pull_request')
    .set('X-GitHub-Delivery', deliveryId)
    .set('Content-Type', 'application/json')
    .send(body.toString());
}

function sendWebhookTo(url: string, body: Buffer, deliveryId: string) {
  return request(url)
    .post('/api/v1/webhooks/github')
    .set('X-Hub-Signature-256', sign(body))
    .set('X-GitHub-Event', 'pull_request')
    .set('X-GitHub-Delivery', deliveryId)
    .set('Content-Type', 'application/json')
    .send(body.toString());
}

function delay(milliseconds: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, milliseconds));
}

function startGatewayInstance(): Promise<GatewayInstance> {
  const child = spawn(
    process.execPath,
    ['--import', 'tsx', 'src/webhook.redis.worker.ts'],
    {
      cwd: resolve(__dirname, '..'),
      env: process.env,
      stdio: ['ignore', 'ignore', 'inherit', 'ipc'],
    },
  );

  return new Promise((resolveInstance, reject) => {
    let settled = false;
    const startupTimeout = setTimeout(() => {
      if (settled) return;
      settled = true;
      child.kill('SIGTERM');
      reject(new Error('Gateway test instance did not start in time'));
    }, 10000);

    child.on('message', (message: unknown) => {
      if (typeof message !== 'object' || message === null || !('type' in message)) {
        return;
      }

      if (message.type === 'error') {
        settled = true;
        clearTimeout(startupTimeout);
        reject(new Error('Gateway test instance failed to start'));
      } else if (
        message.type === 'ready' &&
        'port' in message &&
        typeof message.port === 'number'
      ) {
        settled = true;
        clearTimeout(startupTimeout);
        resolveInstance({
          child,
          url: `http://127.0.0.1:${message.port}`,
        });
      }
    });

    child.once('error', (error) => {
      if (settled) return;
      settled = true;
      clearTimeout(startupTimeout);
      reject(error);
    });

    child.once('exit', (code) => {
      if (settled) return;
      settled = true;
      clearTimeout(startupTimeout);
      reject(new Error(`Gateway test instance exited before startup (${code})`));
    });
  });
}

async function stopGatewayInstance(instance: GatewayInstance): Promise<void> {
  if (instance.child.exitCode !== null) return;

  await new Promise<void>((resolveInstance) => {
    const stopTimeout = setTimeout(() => {
      instance.child.kill('SIGKILL');
      resolveInstance();
    }, 2000);

    instance.child.once('exit', () => {
      clearTimeout(stopTimeout);
      resolveInstance();
    });
    instance.child.kill('SIGTERM');
  });
}

function restoreEnvironment(name: string, value: string | undefined) {
  if (value === undefined) {
    delete process.env[name];
  } else {
    process.env[name] = value;
  }
}

describe('GitHub webhook Redis failure integration', () => {
  jest.setTimeout(10000);

  beforeAll(async () => {
    process.env.GATEWAY_REDIS_COMMAND_TIMEOUT_MS = '100';
    process.env.GITHUB_WEBHOOK_PROCESSING_TIMEOUT_MS = '3000';
    process.env.GITHUB_WEBHOOK_SECRET = SECRET;

    const [{ createApp }, redisModule, queueModule] = await Promise.all([
      import('./app'),
      import('./redis'),
      import('./queue'),
    ]);

    app = createApp().app;
    gatewayRedis = redisModule.redis;
    queue = queueModule;

    const redisUrl = process.env.REDIS_URL;
    if (!redisUrl) throw new Error('Jest Redis URL is not configured');

    admin = new Redis(redisUrl, {
      connectTimeout: 1000,
      commandTimeout: 2500,
      maxRetriesPerRequest: 1,
    });
    subscriber = new Redis(redisUrl, {
      connectTimeout: 1000,
      commandTimeout: 2500,
      maxRetriesPerRequest: 1,
      enableReadyCheck: false,
    });
    subscriber.on('message', (_channel, message) => {
      receivedEvents.push(message);
    });

    await gatewayRedis.connect();
    await Promise.all([
      gatewayRedis.ping(),
      admin.ping(),
      subscriber.subscribe(queue.KEYS.eventsChannel),
    ]);
  });

  afterAll(async () => {
    if (subscriber) await subscriber.quit();
    if (admin) await admin.quit();
    if (gatewayRedis) await gatewayRedis.quit();

    restoreEnvironment(
      'GATEWAY_REDIS_COMMAND_TIMEOUT_MS',
      originalEnvironment.redisCommandTimeout,
    );
    restoreEnvironment(
      'GITHUB_WEBHOOK_PROCESSING_TIMEOUT_MS',
      originalEnvironment.webhookProcessingTimeout,
    );
    restoreEnvironment(
      'GITHUB_WEBHOOK_SECRET',
      originalEnvironment.webhookSecret,
    );
  });

  it('fails on a Redis command timeout and safely deduplicates an uncertain enqueue after recovery', async () => {
    const pauseDurationMs = 1200;
    const deliveryId = crypto.randomUUID();
    const replayDeliveryId = crypto.randomUUID();
    const commitSha = crypto.randomUUID().replaceAll('-', '');
    const body = makeBody(commitSha);
    const bodyHash = crypto.createHash('sha256').update(body).digest('hex');
    const deliveryKey = `github:webhook:delivery:${deliveryId}`;
    const replayDeliveryKey = `github:webhook:delivery:${replayDeliveryId}`;
    const bodyKey = `github:webhook:body:${bodyHash}`;
    const queueKey = queue.KEYS.prQueue;

    try {
      // Pause real Redis command processing so EVAL can time out client-side
      // while its server-side outcome remains uncertain.
      await admin.call('CLIENT', 'PAUSE', pauseDurationMs, 'ALL');

      const startedAt = Date.now();
      const timedOutResponse = await sendWebhook(body, deliveryId);

      expect(Date.now() - startedAt).toBeLessThan(pauseDurationMs);
      expect(timedOutResponse.status).toBe(500);
      expect(timedOutResponse.body).toEqual({ error: 'enqueue_failed' });
      expect(receivedEvents).toHaveLength(0);

      await delay(pauseDurationMs + 100);
      expect(await admin.ping()).toBe('PONG');

      const queuedJobs = (await admin.lrange(queueKey, 0, -1))
        .map((raw) => ({ raw, job: JSON.parse(raw) as { commit_sha: string } }))
        .filter(({ job }) => job.commit_sha === commitSha);
      expect(queuedJobs).toHaveLength(1);
      expect(await admin.exists(deliveryKey)).toBe(1);
      expect(await admin.exists(bodyKey)).toBe(1);

      const sameDeliveryRetry = await sendWebhook(body, deliveryId);
      expect(sameDeliveryRetry.status).toBe(200);
      expect(sameDeliveryRetry.body).toEqual({ status: 'duplicate' });

      const bodyReplay = await sendWebhook(body, replayDeliveryId);
      expect(bodyReplay.status).toBe(409);
      expect(bodyReplay.body).toEqual({ error: 'replay_detected' });
      expect(await admin.exists(replayDeliveryKey)).toBe(0);

      await delay(30);
      expect(receivedEvents).toHaveLength(0);
      expect(
        (await admin.lrange(queueKey, 0, -1))
          .map((raw) => JSON.parse(raw) as { commit_sha: string })
          .filter((job) => job.commit_sha === commitSha),
      ).toHaveLength(1);
    } finally {
      await delay(pauseDurationMs + 100);
      const remainingJobs = await admin.lrange(queueKey, 0, -1);
      for (const raw of remainingJobs) {
        const job = JSON.parse(raw) as { commit_sha: string };
        if (job.commit_sha === commitSha) {
          await admin.lrem(queueKey, 0, raw);
        }
      }
      await admin.del(deliveryKey, replayDeliveryKey, bodyKey);
      receivedEvents = [];
    }
  });

  it('deduplicates concurrent deliveries across independent gateway instances', async () => {
    const instances: GatewayInstance[] = [];
    const deliveryId = crypto.randomUUID();
    const replayDeliveryIds = [crypto.randomUUID(), crypto.randomUUID()];
    const commitSha = crypto.randomUUID().replaceAll('-', '');
    const body = makeBody(commitSha);
    const bodyHash = crypto.createHash('sha256').update(body).digest('hex');
    const bodyKey = `github:webhook:body:${bodyHash}`;
    const allDeliveryKeys = [
      deliveryId,
      ...replayDeliveryIds,
    ].map((id) => `github:webhook:delivery:${id}`);

    receivedEvents = [];

    try {
      instances.push(await startGatewayInstance());
      instances.push(await startGatewayInstance());

      expect(instances[0].child.pid).not.toBe(instances[1].child.pid);
      expect(instances[0].url).not.toBe(instances[1].url);

      const concurrentResponses = await Promise.all([
        sendWebhookTo(instances[0].url, body, deliveryId),
        sendWebhookTo(instances[1].url, body, deliveryId),
      ]);

      expect(concurrentResponses.map(({ status }) => status).sort()).toEqual([
        200,
        202,
      ]);
      expect(
        concurrentResponses.filter(
          ({ status, body: responseBody }) =>
            status === 200 && responseBody.status === 'duplicate',
        ),
      ).toHaveLength(1);
      expect(
        concurrentResponses.filter(
          ({ status, body: responseBody }) =>
            status === 202 && responseBody.status === 'accepted',
        ),
      ).toHaveLength(1);

      const waitForOneEventDeadline = Date.now() + 1000;
      while (
        receivedEvents.length < 1 &&
        Date.now() < waitForOneEventDeadline
      ) {
        await delay(5);
      }
      await delay(30);
      expect(receivedEvents).toHaveLength(1);
      const acceptedResponse = concurrentResponses.find(
        ({ status }) => status === 202,
      );
      expect(JSON.parse(receivedEvents[0])).toMatchObject({
        event: 'PR_QUEUED',
        job_id: acceptedResponse?.body.job_id,
        pr_id: 42,
        github_repo_id: 987654321,
      });

      const replayResponses = await Promise.all([
        sendWebhookTo(instances[0].url, body, replayDeliveryIds[0]),
        sendWebhookTo(instances[1].url, body, replayDeliveryIds[1]),
      ]);
      expect(replayResponses.map(({ status }) => status)).toEqual([409, 409]);
      expect(replayResponses.map(({ body: responseBody }) => responseBody)).toEqual([
        { error: 'replay_detected' },
        { error: 'replay_detected' },
      ]);
      expect(receivedEvents).toHaveLength(1);

      const queuedJobs = (await admin.lrange(queue.KEYS.prQueue, 0, -1))
        .map((raw) => ({ raw, job: JSON.parse(raw) as { commit_sha: string } }))
        .filter(({ job }) => job.commit_sha === commitSha);
      expect(queuedJobs).toHaveLength(1);
      expect(await admin.exists(bodyKey)).toBe(1);
      expect(await admin.exists(allDeliveryKeys[0])).toBe(1);
      expect(await admin.exists(allDeliveryKeys[1])).toBe(0);
      expect(await admin.exists(allDeliveryKeys[2])).toBe(0);
    } finally {
      await Promise.all(instances.map(stopGatewayInstance));

      const queuedItems = await admin.lrange(queue.KEYS.prQueue, 0, -1);
      for (const raw of queuedItems) {
        const job = JSON.parse(raw) as { commit_sha: string };
        if (job.commit_sha === commitSha) {
          await admin.lrem(queue.KEYS.prQueue, 0, raw);
        }
      }
      await admin.del(bodyKey, ...allDeliveryKeys);
      receivedEvents = [];
    }
  });
});
