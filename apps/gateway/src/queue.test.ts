
import Redis from 'ioredis';
import { randomUUID } from 'crypto';
import { config } from './config';
import { enqueueGitHubDelivery } from './queue';
import type { PrJob } from './types';

describe('enqueueGitHubDelivery - Redis integration', () => {
  let client: Redis;
  let queueKey: string;
  const deliveryIds: string[] = [];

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

    await client.del(queueKey, ...reservationKeys);
    deliveryIds.length = 0;
  });

  afterAll(async () => {
    if (client) await client.quit();
  });

  it('enqueues the first delivery', async () => {
    const id = createDeliveryId();

    const result = await enqueueGitHubDelivery(
      id, createJob(), client, queueKey,
    );

    expect(result).toBe(true);
    expect(await client.llen(queueKey)).toBe(1);
  });

  it('rejects duplicate delivery IDs', async () => {
    const id = createDeliveryId();

    const first = await enqueueGitHubDelivery(
      id, createJob(), client, queueKey,
    );

    const second = await enqueueGitHubDelivery(
      id, createJob(), client, queueKey,
    );

    expect(first).toBe(true);
    expect(second).toBe(false);
    expect(await client.llen(queueKey)).toBe(1);
  });

  it('accepts different delivery IDs', async () => {
    const firstId = createDeliveryId();
    const secondId = createDeliveryId();

    const first = await enqueueGitHubDelivery(
      firstId, createJob(), client, queueKey,
    );

    const second = await enqueueGitHubDelivery(
      secondId, createJob(), client, queueKey,
    );

    expect(first).toBe(true);
    expect(second).toBe(true);
    expect(await client.llen(queueKey)).toBe(2);
  });

  it('cleans up reservation after enqueue failure and allows retry', async () => {
    const id = createDeliveryId();
    const reservationKey = `github:webhook:delivery:${id}`;

    // Make LPUSH fail with WRONGTYPE.
    await client.set(queueKey, 'wrong-type');

    await expect(
      enqueueGitHubDelivery(id, createJob(), client, queueKey),
    ).rejects.toThrow();

    expect(await client.exists(reservationKey)).toBe(0);

    // Restore the queue and retry the same delivery.
    await client.del(queueKey);

    const retry = await enqueueGitHubDelivery(
      id, createJob(), client, queueKey,
    );

    expect(retry).toBe(true);
    expect(await client.llen(queueKey)).toBe(1);
  });
});
