'use client';

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { io, type Socket } from 'socket.io-client';
import type { AgentEvent } from '@/lib/types';

type ConnectionState = 'connecting' | 'connected' | 'disconnected';

interface SocketContextValue {
  /** Newest-first buffer of realtime pipeline events. */
  events: AgentEvent[];
  connection: ConnectionState;
  /** Latest event for a specific PR id (live report updates). */
  latestForPr: (prId: number) => AgentEvent | undefined;
  subscribeRepository: (githubRepoId: number) => () => void;
}

const SocketContext = createContext<SocketContextValue | null>(null);

export function SocketProvider({ children }: { children: ReactNode }) {
  const [events, setEvents] = useState<AgentEvent[]>([]);
  const [connection, setConnection] = useState<ConnectionState>('connecting');
  const socketRef = useRef<Socket | null>(null);
  const repositorySubscriptionsRef = useRef(new Set<number>());

  useEffect(() => {
    let socket: Socket | null = null;
    let cancelled = false;

    async function connectSocket() {
      try {
        const response = await fetch('/api/runtime-config', {
          cache: 'no-store',
        });

        if (!response.ok) {
          throw new Error('Failed to load runtime configuration');
        }

        const runtimeConfig: { socketUrl: string } = await response.json();

        if (cancelled) return;

        socket = io(runtimeConfig.socketUrl, {
          path: '/events',
          transports: ['websocket', 'polling'],
          withCredentials: true,
        });

        socketRef.current = socket;

        socket.on('connect', () => {
          setConnection('connected');
          repositorySubscriptionsRef.current.forEach((githubRepoId) => {
            socket?.emit('join_repository', {
              github_repo_id: githubRepoId,
            });
          });
        });
        socket.on('disconnect', () => setConnection('disconnected'));
        socket.on('connect_error', () => setConnection('disconnected'));
        socket.on('agent_event', (event: AgentEvent) => {
          setEvents((prev) => [event, ...prev].slice(0, 200));
        });
      } catch {
        if (!cancelled) {
          setConnection('disconnected');
        }
      }
    }

    void connectSocket();

    return () => {
      cancelled = true;
      socket?.disconnect();
      socketRef.current = null;
    };
  }, []);

  const subscribeRepository = useCallback((githubRepoId: number) => {
    const subscriptions = repositorySubscriptionsRef.current;
    if (!subscriptions.has(githubRepoId)) {
      subscriptions.add(githubRepoId);
      if (socketRef.current?.connected) {
        socketRef.current.emit('join_repository', {
          github_repo_id: githubRepoId,
        });
      }
    }

    return () => {
      if (subscriptions.delete(githubRepoId) && socketRef.current?.connected) {
        socketRef.current.emit('leave_repository', {
          github_repo_id: githubRepoId,
        });
      }
    };
  }, []);

  const latestForPr = useCallback((prId: number) => events.find((e) => e.pr_id === prId), [events]);

  const value = useMemo(
    () => ({ events, connection, latestForPr, subscribeRepository }),
    [events, connection, latestForPr, subscribeRepository],
  );

  return <SocketContext.Provider value={value}>{children}</SocketContext.Provider>;
}

export function useSocket(): SocketContextValue {
  const ctx = useContext(SocketContext);
  if (!ctx) throw new Error('useSocket must be used within a SocketProvider');
  return ctx;
}

export function RepositorySocketSubscription({ githubRepoId }: { githubRepoId: number }) {
  const { subscribeRepository } = useSocket();

  useEffect(() => subscribeRepository(githubRepoId), [githubRepoId, subscribeRepository]);

  return null;
}
