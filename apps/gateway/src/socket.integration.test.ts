import { createServer } from 'node:http';
import type { AddressInfo } from 'node:net';
import { Server as SocketIOServer } from 'socket.io';
import { io as createClient, type Socket as ClientSocket } from 'socket.io-client';
import { subscribeAgentEvents } from './queue';
import { initSocketServer } from './socket';
import type { AgentEvent } from './types';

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

  function mockSession(
    accessResponse: () => Response = () =>
      new Response(JSON.stringify({ authorized: true }), { status: 200 }),
  ) {
    fetchSpy.mockImplementation(async (input) => {
      if (String(input).endsWith('/api/v1/auth/me')) {
        return new Response(
          JSON.stringify({
            id: 'test-user-id',
            email: 'test@example.com',
            role: 'admin',
          }),
          { status: 200 },
        );
      }

      return accessResponse();
    });
  }

  async function connectWithSession(): Promise<ClientSocket> {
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

    return client;
  }

  async function waitForRoom(client: ClientSocket, room: string) {
    const deadline = Date.now() + 1000;
    while (Date.now() < deadline) {
      const serverSocket = client.id ? socketServer.of('/').sockets.get(client.id) : undefined;
      if (serverSocket?.rooms.has(room)) return;
      await new Promise((resolve) => setTimeout(resolve, 5));
    }

    throw new Error(`Client did not join room ${room}`);
  }

  async function waitForRoomLeave(client: ClientSocket, room: string) {
    const deadline = Date.now() + 1000;
    while (Date.now() < deadline) {
      const serverSocket = client.id ? socketServer.of('/').sockets.get(client.id) : undefined;
      if (!serverSocket?.rooms.has(room)) return;
      await new Promise((resolve) => setTimeout(resolve, 5));
    }

    throw new Error(`Client did not leave room ${room}`);
  }

  async function waitForSocketDisconnect(socketId: string) {
    const deadline = Date.now() + 1000;
    while (Date.now() < deadline) {
      if (!socketServer.of('/').sockets.has(socketId)) return;
      await new Promise((resolve) => setTimeout(resolve, 5));
    }

    throw new Error(`Socket ${socketId} did not disconnect`);
  }

  function relay(event: AgentEvent) {
    const handler = jest.mocked(subscribeAgentEvents).mock.calls[0]?.[0];
    if (!handler) throw new Error('Redis event relay was not registered');
    handler(event);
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

  it('joins and leaves an authorized repository room using the session cookie', async () => {
    mockSession();
    const client = await connectWithSession();
    const githubRepoId = 987654321;
    const room = `repo:${githubRepoId}`;

    client.emit('join_repository', { github_repo_id: githubRepoId });
    await waitForRoom(client, room);

    expect(fetchSpy).toHaveBeenCalledWith(
      expect.stringContaining(`/api/v1/auth/repositories/${githubRepoId}/access`),
      expect.objectContaining({
        headers: { Cookie: 'securepipeline_session=valid-session' },
        signal: expect.any(AbortSignal),
      }),
    );

    client.emit('leave_repository', { github_repo_id: githubRepoId });
    await waitForRoomLeave(client, room);
  });

  it('does not join a repository when access is denied', async () => {
    mockSession(() => new Response(null, { status: 403 }));
    const client = await connectWithSession();
    const denied = new Promise<string>((resolve) => {
      client.once('join_repository_error', resolve);
    });

    client.emit('join_repository', { github_repo_id: 12345 });

    await expect(denied).resolves.toBe('Repository access denied.');
    expect(socketServer.of('/').sockets.get(client.id!)?.rooms.has('repo:12345')).toBe(false);
  });

  it('fails closed when the repository access check times out or errors', async () => {
    mockSession();
    fetchSpy.mockImplementation(async (input) => {
      if (String(input).endsWith('/api/v1/auth/me')) {
        return new Response(JSON.stringify({ id: 'test-user-id' }), {
          status: 200,
        });
      }
      throw new Error('authorization request timed out');
    });

    const client = await connectWithSession();
    const denied = new Promise<string>((resolve) => {
      client.once('join_repository_error', resolve);
    });

    client.emit('join_repository', { github_repo_id: 12345 });

    await expect(denied).resolves.toBe('Authorization service unavailable.');
    expect(socketServer.of('/').sockets.get(client.id!)?.rooms.has('repo:12345')).toBe(false);
  });

  it('rejects invalid repository IDs without checking access', async () => {
    mockSession();
    const client = await connectWithSession();
    const invalid = new Promise<string>((resolve) => {
      client.once('join_repository_error', resolve);
    });

    client.emit('join_repository', { github_repo_id: 0 });

    await expect(invalid).resolves.toBe('Invalid repository ID.');
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    expect(socketServer.of('/').sockets.get(client.id!)?.rooms.has('repo:0')).toBe(false);
  });

  it('does not join if the repository page closes during authorization', async () => {
    let finishAccess!: (response: Response) => void;
    let markAccessStarted!: () => void;
    const accessStarted = new Promise<void>((resolve) => {
      markAccessStarted = resolve;
    });
    fetchSpy.mockImplementation(async (input) => {
      if (String(input).endsWith('/api/v1/auth/me')) {
        return new Response(JSON.stringify({ id: 'test-user-id' }), {
          status: 200,
        });
      }

      markAccessStarted();
      return new Promise<Response>((resolve) => {
        finishAccess = resolve;
      });
    });

    const client = await connectWithSession();
    const serverSocket = socketServer.of('/').sockets.get(client.id!);
    if (!serverSocket) throw new Error('Connected server socket was not found');
    const joinSpy = jest.spyOn(serverSocket, 'join');
    let markLeaveProcessed!: () => void;
    const leaveProcessed = new Promise<void>((resolve) => {
      markLeaveProcessed = resolve;
    });
    const leave = serverSocket.leave.bind(serverSocket);
    jest.spyOn(serverSocket, 'leave').mockImplementation((room) => {
      const result = leave(room);
      markLeaveProcessed();
      return result;
    });

    client.emit('join_repository', { github_repo_id: 12345 });
    await accessStarted;
    client.emit('leave_repository', { github_repo_id: 12345 });
    await leaveProcessed;
    finishAccess(
      new Response(JSON.stringify({ authorized: true }), {
        status: 200,
      }),
    );

    await new Promise<void>((resolve) => setImmediate(resolve));
    await new Promise<void>((resolve) => setImmediate(resolve));
    expect(joinSpy).not.toHaveBeenCalled();
    expect(serverSocket.rooms.has('repo:12345')).toBe(false);
  });

  it('relays events only to the matching repository and drops invalid IDs', async () => {
    mockSession();
    const first = await connectWithSession();
    const second = await connectWithSession();
    const firstRepoId = 111;
    const secondRepoId = 222;
    const firstEvents: AgentEvent[] = [];
    const secondEvents: AgentEvent[] = [];
    first.on('agent_event', (event: AgentEvent) => firstEvents.push(event));
    second.on('agent_event', (event: AgentEvent) => secondEvents.push(event));

    first.emit('join_repository', { github_repo_id: firstRepoId });
    second.emit('join_repository', { github_repo_id: secondRepoId });
    await Promise.all([
      waitForRoom(first, `repo:${firstRepoId}`),
      waitForRoom(second, `repo:${secondRepoId}`),
    ]);

    const event = (github_repo_id: number): AgentEvent => ({
      job_id: 'job-1',
      pr_id: 9,
      github_repo_id,
      event: 'PR_QUEUED',
      timestamp: new Date().toISOString(),
    });

    relay(event(firstRepoId));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(firstEvents).toHaveLength(1);
    expect(secondEvents).toHaveLength(0);

    relay(event(0));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(firstEvents).toHaveLength(1);
    expect(secondEvents).toHaveLength(0);

    relay(event(secondRepoId));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(firstEvents).toHaveLength(1);
    expect(secondEvents).toHaveLength(1);
  });

  it('re-authenticates and restores only authorized repository rooms after reconnect', async () => {
    const authorizedRepoId = 987654321;
    const unauthorizedRepoId = 12345;
    const authorizationChecks = new Map<number, number>();
    const authenticatedCookies: string[] = [];

    fetchSpy.mockImplementation(async (input, init) => {
      const url = String(input);
      if (url.endsWith('/api/v1/auth/me')) {
        authenticatedCookies.push(new Headers(init?.headers).get('Cookie') ?? '');
        return new Response(JSON.stringify({ id: 'test-user-id' }), {
          status: 200,
        });
      }

      const accessMatch = url.match(/\/api\/v1\/auth\/repositories\/(\d+)\/access$/);
      if (!accessMatch) throw new Error(`Unexpected authorization request: ${url}`);

      const repositoryId = Number(accessMatch[1]);
      authorizationChecks.set(repositoryId, (authorizationChecks.get(repositoryId) ?? 0) + 1);
      return new Response(
        JSON.stringify({ authorized: repositoryId === authorizedRepoId }),
        { status: 200 },
      );
    });

    const joinSpies = new Map<string, jest.SpyInstance>();
    socketServer.on('connection', (socket) => {
      joinSpies.set(socket.id, jest.spyOn(socket, 'join'));
    });

    const intendedRepositories = new Set([authorizedRepoId, unauthorizedRepoId]);
    const client = makeClient({
      extraHeaders: {
        Cookie: 'securepipeline_session=valid-session',
      },
    });
    const receivedEvents: AgentEvent[] = [];
    const joinErrors: string[] = [];
    client.on('agent_event', (event: AgentEvent) => receivedEvents.push(event));
    client.on('join_repository_error', (message: string) => joinErrors.push(message));
    client.on('connect', () => {
      intendedRepositories.forEach((githubRepoId) => {
        client.emit('join_repository', { github_repo_id: githubRepoId });
      });
    });

    const waitForConnect = () =>
      new Promise<void>((resolve, reject) => {
        client.once('connect', resolve);
        client.once('connect_error', reject);
      });
    const firstDenied = new Promise<string>((resolve) => {
      client.once('join_repository_error', resolve);
    });
    const firstConnect = waitForConnect();
    client.connect();
    await firstConnect;

    await Promise.all([
      waitForRoom(client, `repo:${authorizedRepoId}`),
      expect(firstDenied).resolves.toBe('Repository access denied.'),
    ]);

    const firstSocketId = client.id;
    if (!firstSocketId) throw new Error('Connected client has no socket ID');
    const firstJoinSpy = joinSpies.get(firstSocketId);
    expect(firstJoinSpy?.mock.calls.filter(([room]) => room === `repo:${authorizedRepoId}`))
      .toHaveLength(1);
    expect(firstJoinSpy?.mock.calls.filter(([room]) => room === `repo:${unauthorizedRepoId}`))
      .toHaveLength(0);
    expect(
      socketServer
        .of('/')
        .sockets.get(firstSocketId)
        ?.rooms.has(`repo:${unauthorizedRepoId}`),
    ).toBe(false);

    const disconnected = new Promise<void>((resolve) => {
      client.once('disconnect', () => resolve());
    });
    client.disconnect();
    await disconnected;
    await waitForSocketDisconnect(firstSocketId);

    const secondDenied = new Promise<string>((resolve) => {
      client.once('join_repository_error', resolve);
    });
    const secondConnect = waitForConnect();
    client.connect();
    await secondConnect;

    await Promise.all([
      waitForRoom(client, `repo:${authorizedRepoId}`),
      expect(secondDenied).resolves.toBe('Repository access denied.'),
    ]);

    const secondSocketId = client.id;
    if (!secondSocketId) throw new Error('Reconnected client has no socket ID');
    const secondJoinSpy = joinSpies.get(secondSocketId);
    expect(secondJoinSpy?.mock.calls.filter(([room]) => room === `repo:${authorizedRepoId}`))
      .toHaveLength(1);
    expect(secondJoinSpy?.mock.calls.filter(([room]) => room === `repo:${unauthorizedRepoId}`))
      .toHaveLength(0);
    expect(
      socketServer
        .of('/')
        .sockets.get(secondSocketId)
        ?.rooms.has(`repo:${unauthorizedRepoId}`),
    ).toBe(false);
    expect(authenticatedCookies).toEqual([
      'securepipeline_session=valid-session',
      'securepipeline_session=valid-session',
    ]);
    expect(authorizationChecks).toEqual(
      new Map([
        [authorizedRepoId, 2],
        [unauthorizedRepoId, 2],
      ]),
    );
    expect(joinErrors).toEqual([
      'Repository access denied.',
      'Repository access denied.',
    ]);

    const event: AgentEvent = {
      job_id: 'reconnected-job',
      pr_id: 9,
      github_repo_id: authorizedRepoId,
      event: 'PR_QUEUED',
      timestamp: new Date().toISOString(),
    };
    const delivered = new Promise<void>((resolve) => {
      client.once('agent_event', () => resolve());
    });
    relay(event);
    await delivered;
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(receivedEvents).toEqual([event]);
  });
});
