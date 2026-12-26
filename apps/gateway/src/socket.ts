/**
 * Socket.io /events namespace — M3.3
 *
 * - Auth: validates the HTTP-only session cookie through the agent service.
 * - Clients join authorized repository rooms for targeted updates.
 * - Subscribes to Redis `agent:events` Pub/Sub and re-emits to connected clients.
 *
 * Source of truth: Tech_Stack_and_Architecture_Spec.md §5.3,
 *                  Database_Schema_and_Data_Model.md §3.
 */
import { type Server as HttpServer } from 'node:http';
import { Server, type Socket } from 'socket.io';
import pino from 'pino';
import { config } from './config';
import { subscribeAgentEvents } from './queue';
import type { AgentEvent } from './types';

const logger = pino({ name: 'socket' });

function getSessionCookie(socket: Socket): string | undefined {
  return socket.handshake.headers.cookie
    ?.split(';')
    .map((part) => part.trim())
    .find((part) => part.startsWith('securepipeline_session='));
}

/** Initialize Socket.io on the shared HTTP server and start the Redis relay. */
export function initSocketServer(httpServer: HttpServer): Server {
  const io = new Server(httpServer, {
    path: '/events',
    cors: {
      origin: config.socketCorsOrigin,
      credentials: true,
    },
    transports: ['websocket', 'polling'],
  });

  // --- Database-backed session authentication ---
  io.use(async (socket: Socket, next) => {
    const sessionCookie = getSessionCookie(socket);

    if (!sessionCookie) {
      return next(new Error('unauthorized'));
    }

    try {
      const response = await fetch(`${config.agentServiceUrl}/api/v1/auth/me`, {
        method: 'GET',
        headers: {
          Cookie: sessionCookie,
        },
        signal: AbortSignal.timeout(3000),
      });

      if (response.status === 401 || response.status === 403) {
        return next(new Error('unauthorized'));
      }

      if (!response.ok) {
        logger.error({ status: response.status }, 'socket_session_validation_failed');
        return next(new Error('authentication_unavailable'));
      }

      const user = await response.json();

      socket.data.user = user;

      return next();
    } catch {
      logger.error('socket_session_validation_unavailable');
      return next(new Error('authentication_unavailable'));
    }
  });

  // --- Connection handling ---
  io.on('connection', (socket: Socket) => {
    logger.info({ socket_id: socket.id }, 'socket_connected');
    const repositoryJoinRequests = new Map<number, symbol>();

    socket.on('join_repository', async (payload: { github_repo_id: number }) => {
      const { github_repo_id } = payload ?? {};

      if (!Number.isSafeInteger(github_repo_id) || github_repo_id <= 0) {
        socket.emit('join_repository_error', 'Invalid repository ID.');
        return;
      }

      const requestToken = Symbol();
      repositoryJoinRequests.set(github_repo_id, requestToken);
      const isCurrentRequest = () => repositoryJoinRequests.get(github_repo_id) === requestToken;

      try {
        const sessionCookie = getSessionCookie(socket);
        if (!sessionCookie) {
          if (isCurrentRequest()) {
            socket.emit('join_repository_error', 'Unauthorized.');
          }
          return;
        }

        const response = await fetch(
          `${config.agentServiceUrl}/api/v1/auth/repositories/${github_repo_id}/access`,
          {
            method: 'GET',
            headers: { Cookie: sessionCookie },
            signal: AbortSignal.timeout(3000),
          },
        );

        if (!isCurrentRequest()) return;

        if (response.status === 401 || response.status === 403) {
          socket.emit('join_repository_error', 'Repository access denied.');
          return;
        }

        if (!response.ok) {
          logger.error({ status: response.status }, 'repository_access_check_failed');
          socket.emit('join_repository_error', 'Authorization service unavailable.');
          return;
        }

        const body: unknown = await response.json();
        if (!isCurrentRequest()) return;

        if (
          typeof body !== 'object' ||
          body === null ||
          !('authorized' in body) ||
          body.authorized !== true
        ) {
          socket.emit('join_repository_error', 'Repository access denied.');
          return;
        }

        const room = `repo:${github_repo_id}`;
        await socket.join(room);
        if (!isCurrentRequest()) {
          await socket.leave(room);
          return;
        }

        logger.debug({ socket_id: socket.id, room }, 'socket_joined_repository_room');
      } catch (error) {
        if (isCurrentRequest()) {
          logger.error({ error }, 'repository_access_check_unavailable');
          socket.emit('join_repository_error', 'Authorization service unavailable.');
        }
      } finally {
        if (isCurrentRequest()) {
          repositoryJoinRequests.delete(github_repo_id);
        }
      }
    });

    socket.on('leave_repository', (payload: { github_repo_id: number }) => {
      const { github_repo_id } = payload ?? {};

      if (!Number.isSafeInteger(github_repo_id) || github_repo_id <= 0) {
        return;
      }

      repositoryJoinRequests.delete(github_repo_id);
      const room = `repo:${github_repo_id}`;
      socket.leave(room);

      logger.debug({ socket_id: socket.id, room }, 'socket_left_repository_room');
    });

    socket.on('disconnect', (reason) => {
      logger.info({ socket_id: socket.id, reason }, 'socket_disconnected');
    });
  });

  // --- Redis Pub/Sub → Socket.io relay ---
  subscribeAgentEvents((event: AgentEvent) => {
    if (!Number.isSafeInteger(event?.github_repo_id) || event.github_repo_id <= 0) {
      logger.warn({ github_repo_id: event?.github_repo_id }, 'event_relay_invalid_repository_id');
      return;
    }

    io.to(`repo:${event.github_repo_id}`).emit('agent_event', event);

    logger.debug(
      {
        event: event.event,
        github_repo_id: event.github_repo_id,
        pr_id: event.pr_id,
        job_id: event.job_id,
      },
      'event_relayed',
    );
  });

  logger.info('socket.io /events namespace ready');
  return io;
}
