import type { AddressInfo } from 'node:net';
import { createApp } from './app';
import { redis } from './redis';

async function start() {
  await redis.connect();

  const { server, io } = createApp();
  server.once('error', () => {
    process.send?.({ type: 'error' });
    process.exit(1);
  });

  process.once('SIGTERM', () => {
    io.close(() => {
      void redis.quit().finally(() => process.exit(0));
    });
  });

  server.listen(0, '127.0.0.1', () => {
    const address = server.address() as AddressInfo;
    process.send?.({ type: 'ready', port: address.port });
  });
}

void start().catch(() => {
  process.send?.({ type: 'error' });
  process.exit(1);
});
