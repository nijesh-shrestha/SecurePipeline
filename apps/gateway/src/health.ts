import { Router, type Request, type Response } from 'express';
import { redis } from './redis';

export const healthRouter = Router();

/** Liveness — the process is up. No dependencies touched. */
healthRouter.get('/healthz', (_req: Request, res: Response) => {
  res.status(200).json({ status: 'ok', service: 'securepipeline-gateway' });
});

/** Readiness — dependencies (Redis) are reachable. Postgres is owned by the agent service. */
healthRouter.get('/readyz', async (_req: Request, res: Response) => {
  const checks: Record<string, 'up' | 'down'> = {};
  let ok = true;

  try {
    await redis.ping();
    checks.redis = 'up';
  } catch {
    checks.redis = 'down';
    ok = false;
  }

  res.status(ok ? 200 : 503).json({ status: ok ? 'ok' : 'error', checks });
});