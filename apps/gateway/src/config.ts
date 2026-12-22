/**
 * Gateway configuration — single source of truth for env vars.
 * Maps to the schema documented in .env.example.
 */
import 'dotenv/config';

function positiveIntegerEnv(name: string, defaultValue: number): number {
  const value = Number(process.env[name] ?? defaultValue);

  if (!Number.isSafeInteger(value) || value < 1) {
    throw new Error(`${name} must be a positive integer`);
  }

  return value;
}

const githubWebhookReplayWindowSeconds = positiveIntegerEnv(
  'GITHUB_WEBHOOK_REPLAY_WINDOW_SECONDS',
  600,
);
const redisCommandTimeoutMs = positiveIntegerEnv(
  'GATEWAY_REDIS_COMMAND_TIMEOUT_MS',
  1500,
);
const webhookProcessingTimeoutMs = positiveIntegerEnv(
  'GITHUB_WEBHOOK_PROCESSING_TIMEOUT_MS',
  5000,
);

export const config = {
  port: Number(process.env.PORT ?? 4000),
  nodeEnv: process.env.NODE_ENV ?? 'development',
  githubWebhookSecret: process.env.GITHUB_WEBHOOK_SECRET ?? '',
  githubWebhookReplayWindowSeconds,
  redisCommandTimeoutMs,
  webhookProcessingTimeoutMs,
  redisUrl: process.env.REDIS_URL ?? 'redis://localhost:16379/0',
  redisUsername: process.env.REDIS_USERNAME || undefined,
  redisPassword: process.env.REDIS_PASSWORD || undefined,
  socketCorsOrigin: process.env.SOCKET_CORS_ORIGIN ?? 'http://localhost:3000',
  agentServiceUrl: process.env.AGENT_SERVICE_URL ?? 'http://localhost:8000',
} as const;

if (config.nodeEnv === 'production') {
  if (!config.githubWebhookSecret) {
    throw new Error('GITHUB_WEBHOOK_SECRET must be set in production');
  }
  if (!process.env.REDIS_URL) {
    throw new Error('REDIS_URL must be set in production');
  }
}