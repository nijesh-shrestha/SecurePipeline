'use client';

import { useState } from 'react';
import { Card, Button, EmptyState } from './ui';
import type { RagHit } from '@/lib/types';

export function RAGSearchTester() {
  const [query, setQuery] = useState('');
  const [results, setResults] = useState<RagHit[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function search() {
    if (!query.trim()) return;
    setLoading(true);
    setError(null);
    try {
      const res = await fetch('/api/proxy/agent/api/v1/rag/search', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query, limit: 5 }),
      });
      if (!res.ok) throw new Error(`${res.status}`);
      setResults(await res.json());
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Search failed');
    } finally {
      setLoading(false);
    }
  }

  return (
    <Card title="RAG Similarity Tester">
      <p className="muted" style={{ fontSize: '0.8rem', marginBottom: '0.75rem' }}>
        Enter a code snippet or description to retrieve matching security rules via pgvector.
      </p>
      <div className="field">
        <textarea
          className="textarea"
          rows={3}
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="e.g. SELECT * FROM users WHERE id = ' + userId"
        />
      </div>
      <Button variant="primary" onClick={search} disabled={loading || !query.trim()}>
        {loading ? 'Searching…' : 'Search rules'}
      </Button>

      {error && <p style={{ color: 'var(--critical)', fontSize: '0.8rem', marginTop: '0.5rem' }}>{error}</p>}

      {results !== null && (
        <div style={{ marginTop: '1rem' }}>
          {results.length === 0 && <EmptyState message="No matching rules found (threshold: 0.75)." />}
          {results.map((hit) => (
            <div key={hit.id} className="rag-result">
              <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'baseline', marginBottom: '0.25rem' }}>
                <span className="badge badge-info">{hit.category}</span>
                <span style={{ fontWeight: 600 }}>{hit.rule_title}</span>
                <span className="muted" style={{ marginLeft: 'auto', fontSize: '0.78rem' }}>
                  similarity: {(hit.similarity * 100).toFixed(1)}%
                </span>
              </div>
              <p className="muted" style={{ fontSize: '0.8rem', margin: 0 }}>
                {hit.content.slice(0, 200)}{hit.content.length > 200 ? '…' : ''}
              </p>
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}
