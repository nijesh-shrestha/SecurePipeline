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
import { publicConfig } from '@/lib/config';
import { getClientToken } from '@/lib/auth';
import type { AgentEvent } from '@/lib/types';

type ConnectionState = 'connecting' | 'connected' | 'disconnected';

interface SocketContextValue {
  /** Newest-first buffer of realtime pipeline events. */
  events: AgentEvent[];
  connection: ConnectionState;
  /** Latest event for a specific PR id (live report updates). */
  latestForPr: (prId: number) => AgentEvent | undefined;
}

const SocketContext = createContext<SocketContextValue | null>(null);

export function SocketProvider({ children }: { children: ReactNode }) {
  const [events, setEvents] = useState<AgentEvent[]>([]);
  const [connection, setConnection] = useState<ConnectionState>('connecting');
  const socketRef = useRef<Socket | null>(null);

  useEffect(() => {
    const socket = io(publicConfig.socketUrl, {
      path: '/events',
      transports: ['websocket', 'polling'],
      auth: { apiKey: getClientToken() },
    });
    socketRef.current = socket;

    socket.on('connect', () => setConnection('connected'));
    socket.on('disconnect', () => setConnection('disconnected'));
    socket.on('connect_error', () => setConnection('disconnected'));
    socket.on('agent_event', (event: AgentEvent) => {
      setEvents((prev) => [event, ...prev].slice(0, 200));
    });

    return () => {
      socket.disconnect();
      socketRef.current = null;
    };
  }, []);

  const latestForPr = useCallback(
    (prId: number) => events.find((e) => e.pr_id === prId),
    [events],
  );

  const value = useMemo(
    () => ({ events, connection, latestForPr }),
    [events, connection, latestForPr],
  );

  return <SocketContext.Provider value={value}>{children}</SocketContext.Provider>;
}

export function useSocket(): SocketContextValue {
  const ctx = useContext(SocketContext);
  if (!ctx) throw new Error('useSocket must be used within a SocketProvider');
  return ctx;
}
