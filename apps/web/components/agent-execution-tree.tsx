'use client';

import { useEffect, useState } from 'react';
import { useSocket } from './socket-provider';
import { Card } from './ui';
import type { AgentEvent, PipelineEventType } from '@/lib/types';

type StepState = 'idle' | 'running' | 'done' | 'failed';

interface TreeStep {
  event: PipelineEventType;
  label: string;
  detail?: string;
  state: StepState;
}

const STEP_ORDER: PipelineEventType[] = [
  'PR_QUEUED',
  'PR_DEQUEUED',
  'DIFF_FETCHED',
  'RAG_QUERY_START',
  'SECURITY_SCAN',
  'PERF_SCAN',
  'TEST_GEN',
  'COMMENTS_POSTED',
  'STATUS_UPDATED',
  'COMPLETED',
];

const STEP_LABELS: Record<string, string> = {
  PR_QUEUED: 'PR queued by gateway',
  PR_DEQUEUED: 'Dequeued by worker',
  DIFF_FETCHED: 'Diff fetched from GitHub',
  RAG_QUERY_START: 'RAG rules lookup',
  SECURITY_SCAN: 'Security Auditor Agent',
  PERF_SCAN: 'Performance Analyst Agent',
  TEST_GEN: 'Unit Test Generator Agent',
  COMMENTS_POSTED: 'Comments posted to GitHub',
  STATUS_UPDATED: 'Commit status updated',
  COMPLETED: 'Pipeline complete',
};

function initSteps(): TreeStep[] {
  return STEP_ORDER.map((ev) => ({
    event: ev,
    label: STEP_LABELS[ev] ?? ev,
    state: 'idle',
  }));
}

function stateFromEvents(events: AgentEvent[], prId: number): TreeStep[] {
  const relevant = events.filter((e) => e.pr_id === prId);
  const evSet = new Set(relevant.map((e) => e.event));
  const failed = evSet.has('FAILED');

  return STEP_ORDER.map((ev) => {
    let state: StepState = 'idle';
    const evIdx = STEP_ORDER.indexOf(ev);
    const lastSeen = STEP_ORDER.filter((e) => evSet.has(e)).pop();
    const lastIdx = lastSeen ? STEP_ORDER.indexOf(lastSeen) : -1;

    if (failed && evIdx > lastIdx) {
      state = 'idle';
    } else if (evSet.has(ev)) {
      // If this step's event was seen and the next was also seen (or we're done), mark done.
      const nextEv = STEP_ORDER[evIdx + 1];
      state = !nextEv || evSet.has(nextEv) || evSet.has('COMPLETED') ? 'done' : 'running';
    } else if (evIdx === lastIdx + 1 && !evSet.has('COMPLETED') && !failed) {
      state = 'running';
    }

    if (failed && ev === 'COMPLETED') {
      state = 'failed';
    }

    const evData = relevant.find((e) => e.event === ev)?.data;
    const detail =
      evData && typeof evData === 'object'
        ? Object.entries(evData as Record<string, unknown>)
            .filter(([k]) => ['bytes', 'rule_count', 'comments', 'state'].includes(k))
            .map(([k, v]) => `${k}: ${v}`)
            .join(', ')
        : undefined;

    return { event: ev, label: STEP_LABELS[ev] ?? ev, state, detail };
  });
}

export function AgentExecutionTree({ prId, initialDone }: { prId: number; initialDone?: boolean }) {
  const { events } = useSocket();
  const [steps, setSteps] = useState<TreeStep[]>(() =>
    initialDone ? initSteps().map((s) => ({ ...s, state: 'done' as StepState })) : initSteps(),
  );

  useEffect(() => {
    const relevant = events.filter((e) => e.pr_id === prId);
    if (relevant.length === 0) return;
    setSteps(stateFromEvents(events, prId));
  }, [events, prId]);

  const icon = (state: StepState) => {
    if (state === 'done') return '✓';
    if (state === 'failed') return '✕';
    return '';
  };

  return (
    <Card title="Agent Execution Pipeline">
      <ul className="tree">
        {steps.map((s) => (
          <li key={s.event} className="tree-node">
            <span className={`tree-icon tree-step-${s.state}`}>{icon(s.state)}</span>
            <span className="tree-step-label">{s.label}</span>
            {s.detail && <span className="tree-step-detail">{s.detail}</span>}
          </li>
        ))}
      </ul>
    </Card>
  );
}
