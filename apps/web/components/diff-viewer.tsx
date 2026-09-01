'use client';

import { useMemo } from 'react';
import { Card, EmptyState } from './ui';

interface DiffLine {
  type: 'added' | 'removed' | 'context' | 'hunk';
  lineNum?: number;
  content: string;
}

function parseDiff(raw: string): Array<{ file: string; lines: DiffLine[] }> {
  const files: Array<{ file: string; lines: DiffLine[] }> = [];
  let current: { file: string; lines: DiffLine[] } | null = null;
  let addLine = 0;

  for (const rawLine of raw.split('\n')) {
    if (rawLine.startsWith('diff --git')) {
      const match = rawLine.match(/b\/(.+)$/);
      current = { file: match?.[1] ?? rawLine, lines: [] };
      files.push(current);
    } else if (rawLine.startsWith('@@')) {
      const match = rawLine.match(/@@ \S+ \+(\d+)/);
      addLine = match ? parseInt(match[1], 10) : 0;
      current?.lines.push({ type: 'hunk', content: rawLine });
    } else if (current) {
      if (rawLine.startsWith('+') && !rawLine.startsWith('+++')) {
        current.lines.push({ type: 'added', lineNum: addLine++, content: rawLine.slice(1) });
      } else if (rawLine.startsWith('-') && !rawLine.startsWith('---')) {
        current.lines.push({ type: 'removed', content: rawLine.slice(1) });
      } else if (!rawLine.startsWith('---') && !rawLine.startsWith('+++')) {
        current.lines.push({ type: 'context', lineNum: addLine++, content: rawLine.slice(1) });
      }
    }
  }

  return files;
}

export function DiffViewer({ diff }: { diff: string | null | undefined }) {
  const files = useMemo(() => (diff ? parseDiff(diff) : []), [diff]);

  if (!diff) {
    return (
      <Card title="Diff">
        <EmptyState message="No diff captured for this scan." />
      </Card>
    );
  }

  return (
    <Card title={`Diff (${files.length} file${files.length !== 1 ? 's' : ''})`}>
      {files.length === 0 && <EmptyState message="Empty diff." />}
      {files.map((f) => (
        <div key={f.file} className="diff-file">
          <div className="diff-file-head">{f.file}</div>
          {f.lines.map((line, i) => (
            <div
              key={i}
              className={`diff-line${
                line.type === 'added'
                  ? ' line-added'
                  : line.type === 'removed'
                    ? ' line-removed'
                    : line.type === 'hunk'
                      ? ' line-hunk'
                      : ''
              }`}
            >
              {line.type !== 'hunk' ? (
                <>
                  <span className="ln">{line.lineNum ?? ''}</span>
                  <span className="code">
                    {line.type === 'added' ? '+' : line.type === 'removed' ? '-' : ' '}
                    {line.content}
                  </span>
                </>
              ) : (
                <span className="code" style={{ paddingLeft: '0.5rem' }}>
                  {line.content}
                </span>
              )}
            </div>
          ))}
        </div>
      ))}
    </Card>
  );
}
