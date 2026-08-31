import { randomUUID } from 'node:crypto';
import { createServer } from 'node:http';
import cors from 'cors';
import express from 'express';
import helmet from 'helmet';
import pino from 'pino';
import { config } from './config';
import { healthRouter } from './health';
import { redis } from './redis';

const logger = pino();

const app = express();

app.disable('x-powered-by');

// Request tracing — correlate every log line across the pipeline.
app.use((req, res, next) => {
  req.trace_id = randomUUID();
  next();
});

app.use(
  helmet({
    crossOriginResourcePolicy: { policy: 'cross-origin' }, // socket.io cors
  }),
);
app.use(
  cors({
    origin: config.socketCorsOrigin,
    credentials: true,
  }),
);

app.use(express.json({ limit: '1mb' }));
app.use(healthRouter);

// Structured request logging.
app.use((req, res, next) => {
  res.on('finish', () => {
    logger.info(
      {
        trace_id: req.trace_id,
        method: req.method,
        path: req.path,
        status: res.statusCode,
      },
      'http_request',
    );
  });
  next();
});

// 404 + error handlers.
app.use((_req, res) => {
  res.status(404).json({ error: 'not_found' });
});

app.use(
  (err: Error, req: express.Request, res: express.Response, _next: express.NextFunction) => {
    logger.error({ trace_id: req.trace_id, err }, 'unhandled_error');
    res.status(500).json({ error: 'internal_error' });
  },
);

const server = createServer(app);

// The Socket.io `/events` namespace is mounted here in M3 — the shared HTTP
// server is kept because WebSocket upgrade and HTTP need the same listener.

async function start(): Promise<void> {
  await redis.connect(); // no-op if already connected; fails fast if Redis is unreachable at boot
  server.listen(config.port, () => {
    logger.info({ port: config.port }, 'gateway listening');
  });
}

start().catch((err) => {
  logger.error({ err }, 'fatal startup error');
  process.exit(1);
});