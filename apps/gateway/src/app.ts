import { randomUUID } from 'node:crypto';
import { createServer } from 'node:http';
import cors from 'cors';
import express from 'express';
import helmet from 'helmet';
import pino from 'pino';
import { config } from './config';
import { healthRouter } from './health';
import { redis } from './redis';
import { webhookRouter } from './webhook';
import { initSocketServer } from './socket';

const logger = pino();

function isPayloadTooLargeError(err: Error): boolean {
  return (
    ('type' in err && err.type === 'entity.too.large') ||
    ('status' in err && err.status === 413) ||
    ('statusCode' in err && err.statusCode === 413)
  );
}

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

// Raw body capture — saves the original Buffer before express.json() parses it,
// so the webhook handler can verify the HMAC signature against the exact bytes
// GitHub signed. (Buffer is attached as req.rawBody; express.json still runs
// and populates req.body as usual.)
app.use(
  express.json({
    limit: '1mb',
    verify: (req, _res, buf) => {
      (req as Express.Request).rawBody = buf;
    },
  }),
);
app.use(healthRouter);
app.use(webhookRouter);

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
    if (isPayloadTooLargeError(err)) {
      logger.warn({ trace_id: req.trace_id }, 'request_payload_too_large');
      res.status(413).json({ error: 'payload_too_large' });
      return;
    }

    logger.error({ trace_id: req.trace_id, err }, 'unhandled_error');
    res.status(500).json({ error: 'internal_error' });
  },
);

export function createApp() {
  const server = createServer(app);
  // Socket.io `/events` namespace — streams agent pipeline events to the dashboard.
  const io = initSocketServer(server);
  return { app, server, io };
}

async function start(server: ReturnType<typeof createServer>): Promise<void> {
  await redis.connect(); // fails fast if Redis is unreachable at boot
  server.listen(config.port, () => {
    logger.info({ port: config.port }, 'gateway listening');
  });
}

// Auto-start only when run directly (not when imported by tests).
if (require.main === module) {
  const { server } = createApp();
  start(server).catch((err) => {
    logger.error({ err }, 'fatal startup error');
    process.exit(1);
  });
}