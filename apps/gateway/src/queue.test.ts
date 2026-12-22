
import Redis from 'ioredis';
import { createHash, randomUUID } from 'node:crypto';
import { config } from './config';
import { enqueueGitHubDelivery } from './queue';
import type { PrJob } from './types';

describe('enqueueGitHubDelivery - Redis integration', () => {
  let client: Redis;
  let queueKey: string;
  const deliveryIds: string[] = [];
  const rawBodies: Buffer[] = [];

  const createDeliveryId = () => {
    const id = randomUUID();
    deliveryIds.push(id);
    return id;
  };

  const createJob = (): PrJob => ({
    job_id: randomUUID(),
    github_repo_id: 12345,
    pr_number: 10,
    commit_sha: 'abcdef1234567890',
    diff_url: 'https://github.com/example/repo/pull/10.diff',
    enqueued_at: new Date().toISOString(),
    repo_name: 'example/repo',
  });

  const createRawBody = (): Buffer => {
    const body = Buffer.from(randomUUID());
    rawBodies.push(body);
    return body;
  };

  const bodyReplayKey = (body: Buffer): string =>
    `github:webhook:body:${createHash('sha256').update(body).digest('hex')}`;

  const enqueue = (
    deliveryId: string,
    rawBody: Buffer,
    job: PrJob = createJob(),
  ) => enqueueGitHubDelivery(deliveryId, rawBody, job, client, queueKey);

  beforeAll(async () => {
    client = new Redis(config.redisUrl, {
      lazyConnect: true,
      connectTimeout: 5000,
      maxRetriesPerRequest: 1,
    });

    await client.connect();
    queueKey = `test:pr:queue:${randomUUID()}`;
  });

  afterEach(async () => {
    const reservationKeys = deliveryIds.map(
      (id) => `github:webhook:delivery:${id}`,
    );
    const bodyKeys = rawBodies.map(bodyReplayKey);

    await client.del(queueKey, ...reservationKeys, ...bodyKeys);
    deliveryIds.length = 0;
    rawBodies.length = 0;
  });

  afterAll(async () => {
    if (client) await client.quit();
  });

  it('enqueues the first delivery', async () => {
    const id = createDeliveryId();
    const body = createRawBody();

    const result = await enqueue(id, body);

    expect(result).toBe('enqueued');
    expect(await client.llen(queueKey)).toBe(1);
    expect(await client.ttl(bodyReplayKey(body))).toBe(
      config.githubWebhookReplayWindowSeconds,
    );
  });

  it('rejects duplicate delivery IDs', async () => {
    const id = createDeliveryId();
    const firstBody = createRawBody();

    const first = await enqueue(id, firstBody);

    const second = await enqueue(id, createRawBody());

    expect(first).toBe('enqueued');
    expect(second).toBe('duplicate_delivery');
    expect(await client.llen(queueKey)).toBe(1);
  });

  it('rejects the same raw body with a different delivery ID', async () => {
    const body = createRawBody();
    const firstId = createDeliveryId();
    const secondId = createDeliveryId();

    const first = await enqueue(firstId, body);
    const second = await enqueue(secondId, body);

    expect(first).toBe('enqueued');
    expect(second).toBe('replay_detected');
    expect(await client.llen(queueKey)).toBe(1);
    expect(await client.exists(`github:webhook:delivery:${secondId}`)).toBe(0);
  });

  it('enqueues only once for concurrent submissions of the same body', async () => {
    const body = createRawBody();
    const submissions = Array.from({ length: 8 }, () =>
      enqueue(createDeliveryId(), body),
    );

    const results = await Promise.all(submissions);

    expect(results.filter((result) => result === 'enqueued')).toHaveLength(1);
    expect(results.filter((result) => result === 'replay_detected')).toHaveLength(7);
    expect(await client.llen(queueKey)).toBe(1);
  });

  it('accepts the same body again after the replay key expires', async () => {
    const body = createRawBody();
    const firstId = createDeliveryId();
    const secondId = createDeliveryId();

    expect(await enqueue(firstId, body)).toBe('enqueued');
    await client.expire(bodyReplayKey(body), 1);
    await new Promise((resolve) => setTimeout(resolve, 1100));

    expect(await enqueue(secondId, body)).toBe('enqueued');
    expect(await client.llen(queueKey)).toBe(2);
  });

  it('cleans up reservation after enqueue failure and allows retry', async () => {
    const id = createDeliveryId();
    const body = createRawBody();
    const reservationKey = `github:webhook:delivery:${id}`;
    const replayKey = bodyReplayKey(body);

    // Make LPUSH fail with WRONGTYPE.
    await client.set(queueKey, 'wrong-type');

    await expect(
      enqueue(id, body),
    ).rejects.toThrow();

    expect(await client.exists(reservationKey)).toBe(0);
    expect(await client.exists(replayKey)).toBe(0);

    // Restore the queue and retry the same delivery.
    await client.del(queueKey);

    const retry = await enqueue(id, body);

    expect(retry).toBe('enqueued');
    expect(await client.llen(queueKey)).toBe(1);
  });
});
