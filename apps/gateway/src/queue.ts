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