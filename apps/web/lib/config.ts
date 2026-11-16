/** Runtime environment access for the dashboard. */
/**
 * Server-only backend URLs. These are NOT prefixed with NEXT_PUBLIC_ and must
 * only be referenced from Server Components / route handlers / middleware.
 */
export const serverConfig = {
  agentServiceUrl: process.env.AGENT_SERVICE_URL ?? 'http://localhost:8000',
  gatewayUrl: process.env.GATEWAY_URL ?? 'http://localhost:4000',
  nextAuthSecret: process.env.NEXTAUTH_SECRET ?? '',
} as const;
