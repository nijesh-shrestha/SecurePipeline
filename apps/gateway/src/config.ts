/**
 * Gateway configuration — single source of truth for env vars.
 * Maps to the schema documented in .env.example.
 */
import 'dotenv/config';

export const config = {
  port: Number(process.env.PORT ?? 4000),
  nodeEnv: process.env.NODE_ENV ?? 'development',
  githubWebhookSecret: process.env.GITHUB_WEBHOOK_SECRET ?? '',
  redisUrl: process.env.REDIS_URL ?? 'redis://:redis_local@localhost:16379/0',
  socketCorsOrigin: process.env.SOCKET_CORS_ORIGIN ?? 'http://localhost:3000',
  agentServiceUrl: process.env.AGENT_SERVICE_URL ?? 'http://localhost:8000',
} as const;