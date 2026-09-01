/**
 * Socket.io /events namespace — M3.3
 *
 * - Auth: validates `x-api-key` query param (shared token from NEXTAUTH_SECRET).
 * - On connect: joins `pr:{pr_id}` room (targeted) + `dashboard` room (global).
 * - Subscribes to Redis `agent:events` Pub/Sub and re-emits to connected clients.
 *
 * Source of truth: Tech_Stack_and_Architecture_Spec.md §5.3,
 *                  Database_Schema_and_Data_Model.md §3.
 */
import { type Server as HttpServer } from 'node:http';
import { Server, type Socket } from 'socket.io';
import pino from 'pino';
import { config } from './config';
import { subscribeAgentEvents, KEYS } from './queue';
import type { AgentEvent } from './types';

const logger = pino({ name: 'socket' });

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

  // --- Auth middleware ---
  io.use((socket: Socket, next) => {
    const apiKey =
      socket.handshake.auth.apiKey ??
      socket.handshake.query.apiKey;

    if (!config.nextAuthSecret) {
      // Dev mode: skip auth when secret is not configured.
      next();
      return;
    }

    if (apiKey === config.nextAuthSecret) {
      next();
    } else {
      next(new Error('unauthorized'));
    }
  });

  // --- Connection handling ---
  io.on('connection', (socket: Socket) => {
    logger.info({ socket_id: socket.id }, 'socket_connected');

    // Auto-join the global dashboard room.
    socket.join('dashboard');

    // Client can join a PR-specific room for targeted updates.
    socket.on('join_pr', (prId: number) => {
      const room = `pr:${prId}`;
      socket.join(room);
      logger.debug({ socket_id: socket.id, room }, 'socket_joined_pr_room');
    });

    socket.on('leave_pr', (prId: number) => {
      const room = `pr:${prId}`;
      socket.leave(room);
      logger.debug({ socket_id: socket.id, room }, 'socket_left_pr_room');
    });

    socket.on('disconnect', (reason) => {
      logger.info({ socket_id: socket.id, reason }, 'socket_disconnected');
    });
  });

  // --- Redis Pub/Sub → Socket.io relay ---
  subscribeAgentEvents((event: AgentEvent) => {
    // Broadcast to the global dashboard room.
    io.to('dashboard').emit('agent_event', event);

    // Also emit to the PR-specific room if pr_id is present.
    if (event.pr_id) {
      io.to(`pr:${event.pr_id}`).emit('agent_event', event);
    }

    logger.debug(
      { event: event.event, pr_id: event.pr_id, job_id: event.job_id },
      'event_relayed',
    );
  });

  logger.info('socket.io /events namespace ready');
  return io;
}
