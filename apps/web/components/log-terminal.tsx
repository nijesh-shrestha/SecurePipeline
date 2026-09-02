'use client';

import { useEffect, useRef } from 'react';
import { useSocket } from './socket-provider';
import { Card } from './ui';
import type { AgentEvent } from '@/lib/types';

function eventToLine(e: AgentEvent): string {
  const ts = new Date(e.timestamp).toLocaleTimeString();
  const data = e.data ? ' ' + JSON.stringify(e.data) : '';
  return `[${ts}] ${e.event}  pr=${e.pr_id}${data}`;
}

export function LogTerminal({ prId }: { prId: number }) {
  const { events } = useSocket();
  const containerRef = useRef<HTMLDivElement>(null);

  // Lines for this PR, oldest first.
  const lines = events
    .filter((e) => e.pr_id === prId)
    .slice()
    .reverse()
    .map(eventToLine);

  // Auto-scroll to bottom when new lines arrive.
  useEffect(() => {
    const el = containerRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [lines.length]);

  return (
    <Card title="Live Event Log">
      <div className="terminal" ref={containerRef}>
        {lines.length === 0 ? (
          <span className="terminal-caret">$ waiting for pipeline events…</span>
        ) : (
          lines.map((line, i) => (
            <div key={i} className="terminal-line">
              {line}
            </div>
          ))
        )}
        <div className="terminal-caret">▌</div>
      </div>
    </Card>
  );
}
