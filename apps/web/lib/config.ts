/** Runtime environment access for the dashboard. */

/** Client-safe public config (bundled into the browser). */
export const publicConfig = {
  socketUrl: process.env.NEXT_PUBLIC_SOCKET_URL ?? 'http://localhost:4000',
} as const;

/**
 * Server-only backend URLs. These are NOT prefixed with NEXT_PUBLIC_ and must
 * only be referenced from Server Components / route handlers / middleware.
 */
export const serverConfig = {
  agentServiceUrl: process.env.AGENT_SERVICE_URL ?? 'http://localhost:8000',
  gatewayUrl: process.env.GATEWAY_URL ?? 'http://localhost:4000',
  nextAuthSecret: process.env.NEXTAUTH_SECRET ?? '',
} as const;
