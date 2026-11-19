
import { createServer } from 'node:http';
import type { AddressInfo } from 'node:net';
import { Server as SocketIOServer } from 'socket.io';
import { io as createClient, type Socket as ClientSocket } from 'socket.io-client';
import { initSocketServer } from './socket';

jest.mock('./queue', () => ({
  subscribeAgentEvents: jest.fn(),
}));

describe('Socket.IO authentication', () => {
  let httpServer: ReturnType<typeof createServer>;
  let socketServer: SocketIOServer;
  let serverUrl: string;
  let clients: ClientSocket[] = [];
  let fetchSpy: jest.SpyInstance;

  function makeClient(options: Record<string, unknown> = {}) {
    const client = createClient(serverUrl, {
      path: '/events',
      transports: ['websocket'],
      reconnection: false,
      timeout: 2000,
      autoConnect: false,
      ...options,
    });

    clients.push(client);
    return client;
  }

  function expectConnectionError(client: ClientSocket): Promise<Error> {
    return new Promise((resolve, reject) => {
      client.once('connect_error', resolve);
      client.once('connect', () => {
        reject(new Error('Expected connection to be rejected'));
      });

      client.connect();
    });
  }

  beforeEach(async () => {
    clients = [];
    fetchSpy = jest.spyOn(globalThis, 'fetch');

    httpServer = createServer();
    socketServer = initSocketServer(httpServer);

    await new Promise<void>((resolve) => {
      httpServer.listen(0, '127.0.0.1', resolve);
    });

    const address = httpServer.address() as AddressInfo;
    serverUrl = `http://127.0.0.1:${address.port}`;
  });

  afterEach(async () => {
    clients.forEach((client) => client.disconnect());

    await new Promise<void>((resolve) => {
      socketServer.close(() => resolve());
    });

    fetchSpy.mockRestore();
  });

  it('rejects connections without a session cookie', async () => {
    const client = makeClient();
    const error = await expectConnectionError(client);

    expect(error.message).toBe('unauthorized');
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it('rejects an invalid session', async () => {
    fetchSpy.mockResolvedValue({
      ok: false,
      status: 401,
    } as Response);

    const client = makeClient({
      extraHeaders: {
        Cookie: 'securepipeline_session=invalid-session',
      },
    });

    const error = await expectConnectionError(client);

    expect(error.message).toBe('unauthorized');
    expect(fetchSpy).toHaveBeenCalledWith(
      expect.stringContaining('/api/v1/auth/me'),
      expect.objectContaining({
        headers: {
          Cookie: 'securepipeline_session=invalid-session',
        },
      }),
    );
  });

  it('rejects credentials supplied through query parameters', async () => {
    const client = makeClient({
      query: { apiKey: 'old-shared-secret' },
    });

    const error = await expectConnectionError(client);

    expect(error.message).toBe('unauthorized');
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it('returns authentication_unavailable when the auth service is unavailable', async () => {
    fetchSpy.mockResolvedValue({
      ok: false,
      status: 503,
    } as Response);

    const client = makeClient({
      extraHeaders: {
        Cookie: 'securepipeline_session=valid-looking-session',
      },
    });

    const error = await expectConnectionError(client);

    expect(error.message).toBe('authentication_unavailable');
  });

  it('accepts a valid session', async () => {
    fetchSpy.mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({
        id: 'test-user-id',
        email: 'test@example.com',
        role: 'admin',
      }),
    } as Response);

    const client = makeClient({
      extraHeaders: {
        Cookie: 'securepipeline_session=valid-session',
      },
    });

    await new Promise<void>((resolve, reject) => {
      client.once('connect', resolve);
      client.once('connect_error', reject);
      client.connect();
    });

    expect(client.connected).toBe(true);
  });
});
