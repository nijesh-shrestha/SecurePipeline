'use client';

import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { Card, Button, Spinner, EmptyState } from './ui';
import type { SecurityRule } from '@/lib/types';

export function RuleTable({ onAdd }: { onAdd: () => void }) {
  const { data, isLoading, isError } = useQuery<SecurityRule[]>({
    queryKey: ['rules'],
    queryFn: async () => {
      const res = await fetch('/api/proxy/agent/api/v1/rules?limit=100');
      if (!res.ok) throw new Error('rules failed');
      return res.json();
    },
  });

  return (
    <Card
      title={`Security Rules ${data ? `(${data.length})` : ''}`}
      actions={
        <Button variant="primary" onClick={onAdd}>
          + Add rule
        </Button>
      }
    >
      {isLoading && <Spinner />}
      {isError && <EmptyState message="Could not load rules." />}
      {data && data.length === 0 && (
        <EmptyState message="No rules yet — run the seed script or add one." />
      )}
      {data && data.length > 0 && (
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th>#</th>
                <th>Title</th>
                <th>Category</th>
                <th>Embedding</th>
                <th>Created</th>
              </tr>
            </thead>
            <tbody>
              {data.map((r) => (
                <tr key={r.id}>
                  <td style={{ color: 'var(--muted)' }}>{r.id}</td>
                  <td>{r.rule_title}</td>
                  <td>
                    <span className="badge badge-info">{r.category}</span>
                  </td>
                  <td>
                    <span className={r.has_embedding ? 'badge badge-good' : 'badge badge-muted'}>
                      {r.has_embedding ? 'Ready' : 'Pending'}
                    </span>
                  </td>
                  <td style={{ color: 'var(--muted)', fontSize: '0.8rem' }}>
                    {r.created_at ? new Date(r.created_at).toLocaleDateString() : '—'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

export function RuleEditorModal({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const [title, setTitle] = useState('');
  const [category, setCategory] = useState('Custom Policy');
  const [content, setContent] = useState('');
  const [error, setError] = useState<string | null>(null);

  const mutation = useMutation({
    mutationFn: async (payload: { rule_title: string; category: string; content: string }) => {
      const res = await fetch('/api/proxy/agent/api/v1/rules', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail ?? 'Failed to create rule');
      }
      return res.json();
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['rules'] });
      onClose();
    },
    onError: (err: Error) => setError(err.message),
  });

  return (
    <div className="modal-overlay" role="dialog" aria-modal="true" aria-label="Add security rule">
      <div className="modal-panel">
        <div className="modal-header">
          <h3 style={{ margin: 0 }}>Add Security Rule</h3>
          <Button variant="ghost" onClick={onClose}>
            ✕
          </Button>
        </div>
        <p className="muted" style={{ fontSize: '0.8rem', marginBottom: '0.75rem' }}>
          Gemini will generate a vector embedding automatically.
        </p>
        <div className="field">
          <label className="label" htmlFor="rule-title">
            Rule title
          </label>
          <input
            id="rule-title"
            className="input"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="e.g. Prevent SQL injection via ORM"
            required
          />
        </div>
        <div className="field">
          <label className="label" htmlFor="rule-category">
            Category
          </label>
          <input
            id="rule-category"
            className="input"
            value={category}
            onChange={(e) => setCategory(e.target.value)}
            placeholder="OWASP, Custom Policy, Internal…"
          />
        </div>
        <div className="field">
          <label className="label" htmlFor="rule-content">
            Rule content
          </label>
          <textarea
            id="rule-content"
            className="textarea"
            value={content}
            onChange={(e) => setContent(e.target.value)}
            placeholder="Describe the rule, examples of violations, and how to fix them…"
            rows={6}
            required
          />
        </div>
        {error && <p style={{ color: 'var(--critical)', fontSize: '0.8rem' }}>{error}</p>}
        <div className="modal-actions">
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button
            variant="primary"
            disabled={mutation.isPending || !title.trim() || !content.trim()}
            onClick={() => mutation.mutate({ rule_title: title, category, content })}
          >
            {mutation.isPending ? 'Saving…' : 'Save rule'}
          </Button>
        </div>
      </div>
    </div>
  );
}
