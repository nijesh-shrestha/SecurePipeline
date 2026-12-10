/**
 * Redis key helpers for the gateway (and shared contracts).
 *
 * The key patterns and payload shapes are the single contract with the agent
 * service (Python mirror: apps/agent-service/app/queue.py). See
 * `Database_Schema_and_Data_Model.md` §3.
 */
import type Redis from 'ioredis';
import { redis } from './redis';
import type { AgentEvent, PrJob } from './types';

export const KEYS = {
  prQueue: 'pr:queue',
  prDlq: 'pr:dlq',
  eventsChannel: 'agent:events',
  agentSession: (prId: number) => `agent:session:${prId}`,
  diffCache: (sha: string) => `cache:diff:${sha}`,
  AGENT_SESSION_TTL_SECONDS: 60 * 60 * 2,
  DIFF_CACHE_TTL_SECONDS: 60 * 60 * 24,
} as const;

/** Push a job onto `pr:queue` (worker pair: BLPOP). */
export async function enqueuePrJob(job: PrJob, client: Redis = redis): Promise<void> {
  await client.lpush(KEYS.prQueue, JSON.stringify(job));
}

const GITHUB_DELIVERY_TTL_SECONDS = 7 * 24 * 60 * 60;

const ENQUEUE_GITHUB_DELIVERY_SCRIPT = `
  local reserved = redis.call(
    'SET',
    KEYS[1],
    '1',
    'EX',
    ARGV[1],
    'NX'
  )

  if not reserved then
    return 0
  end

  local result = redis.pcall('LPUSH', KEYS[2], ARGV[2])

  if type(result) == 'table' and result.err then
    redis.call('DEL', KEYS[1])
    return redis.error_reply(result.err)
  end

  return 1
`;

/**
 * Atomically deduplicate a GitHub delivery and enqueue its PR job.
 * Returns true when queued, false when already processed.
 */
export async function enqueueGitHubDelivery(
  deliveryId: string,
  job: PrJob,
  client: Redis = redis,
  queueKey: string = KEYS.prQueue,
): Promise<boolean> {
  const result = await client.eval(
    ENQUEUE_GITHUB_DELIVERY_SCRIPT,
    2,
    `github:webhook:delivery:${deliveryId}`,
    queueKey,
    String(GITHUB_DELIVERY_TTL_SECONDS),
    JSON.stringify(job),
  );

  return Number(result) === 1;
}

/** Non-blocking dequeue used by tests/tools (worker uses BLPOP via Python). */
export async function popPrJob(client: Redis = redis): Promise<PrJob | null> {
  const raw = await client.rpop(KEYS.prQueue);
  return raw ? (JSON.parse(raw) as PrJob) : null;
}

/** Track live pipeline state for a PR in the `agent:session:{pr_id}` hash. */
export async function setAgentSession(
  prId: number,
  fields: Record<string, string | number>,
  client: Redis = redis,
): Promise<void> {
  const key = KEYS.agentSession(prId);
  await client.hset(key, Object.fromEntries(Object.entries(fields).map(([k, v]) => [k, String(v)])));
  await client.expire(key, KEYS.AGENT_SESSION_TTL_SECONDS);
}

/** Publish a lifecycle event to the `agent:events` channel. */
export async function publishAgentEvent(event: AgentEvent, client: Redis = redis): Promise<number> {
  return client.publish(KEYS.eventsChannel, JSON.stringify(event));
}

/** Subscribe to `agent:events`; returns an unsubscribe function. */
export async function subscribeAgentEvents(
  onEvent: (event: AgentEvent) => void,
  client: Redis = redis,
): Promise<() => Promise<void>> {
  const sub = client.duplicate();
  await sub.subscribe(KEYS.eventsChannel);
  sub.on('message', (channel: string, message: string) => {
    if (channel === KEYS.eventsChannel) {
      onEvent(JSON.parse(message) as AgentEvent);
    }
  });
  return async () => {
    await sub.unsubscribe(KEYS.eventsChannel);
    sub.disconnect();
  };
}