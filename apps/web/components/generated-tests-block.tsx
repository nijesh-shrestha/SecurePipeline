'use client';

import { useState } from 'react';
import { codeToHtml } from 'shiki';
import { useEffect } from 'react';
import { Card, EmptyState } from './ui';

export function GeneratedTestsBlock({ tests }: { tests: string | null | undefined }) {
  const [highlighted, setHighlighted] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!tests) return;
    let cancelled = false;
    // Detect language by sniffing the content.
    const lang = tests.includes('def test_') || tests.includes('import pytest')
      ? 'python'
      : tests.includes('it(') || tests.includes('describe(')
        ? 'typescript'
        : 'text';

    codeToHtml(tests, {
      lang,
      theme: 'github-dark',
    }).then((html) => {
      if (!cancelled) setHighlighted(html);
    }).catch(() => {
      if (!cancelled) setHighlighted(null);
    });

    return () => { cancelled = true; };
  }, [tests]);

  if (!tests) {
    return (
      <Card title="Generated Tests">
        <EmptyState message="No tests generated for this scan." />
      </Card>
    );
  }

  function copy() {
    if (!tests) return;
    navigator.clipboard.writeText(tests).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    });
  }

  return (
    <Card title="Generated Unit Tests">
      <div className="codeblock" style={{ position: 'relative' }}>
        <button className="btn btn-ghost copy-btn" onClick={copy} type="button">
          {copied ? '✓ Copied' : 'Copy tests'}
        </button>
        {highlighted ? (
          // shiki returns styled HTML; the wrapper just provides the scrollbox.
          <div
            dangerouslySetInnerHTML={{ __html: highlighted }}
            style={{ fontSize: '0.8rem' }}
          />
        ) : (
          <pre style={{ margin: 0 }}>{tests}</pre>
        )}
      </div>
    </Card>
  );
}
