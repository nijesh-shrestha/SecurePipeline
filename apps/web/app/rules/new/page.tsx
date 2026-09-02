'use client';

/**
 * /rules/new — Dedicated page for creating a new security rule.
 *
 * Mirrors the RuleEditorModal flow but as a full page, so it's linkable/navigable
 * directly from external tools or scripts, not just via the modal on /rules.
 *
 * Source of truth: App_Routing_and_UI_Layout_Map.md §1 (rules/new route).
 */
import { useState } from 'react';
import { useRouter } from 'next/navigation';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Card, Button } from '@/components/ui';

const CATEGORIES = [
  'OWASP',
  'Custom Policy',
  'Internal',
  'Injection',
  'Authentication',
  'Cryptography',
  'Authorization',
  'Data Exposure',
  'Misconfiguration',
  'Other',
];

interface RulePayload {
  rule_title: string;
  category: string;
  content: string;
}

export default function NewRulePage() {
  const router = useRouter();
  const qc = useQueryClient();

  const [title, setTitle] = useState('');
  const [category, setCategory] = useState('Custom Policy');
  const [customCategory, setCustomCategory] = useState('');
  const [content, setContent] = useState('');
  const [error, setError] = useState<string | null>(null);

  const mutation = useMutation({
    mutationFn: async (payload: RulePayload) => {
      const res = await fetch('/api/proxy/agent/api/v1/rules', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error((body as { detail?: string }).detail ?? 'Failed to create rule');
      }
      return res.json();
    },
    onSuccess: () => {
      // Invalidate the rules list so /rules picks up the new entry.
      qc.invalidateQueries({ queryKey: ['rules'] });
      router.push('/rules');
    },
    onError: (err: Error) => setError(err.message),
  });

  const effectiveCategory = category === 'Other' ? customCategory : category;
  const canSubmit =
    title.trim().length > 0 &&
    content.trim().length > 0 &&
    effectiveCategory.trim().length > 0 &&
    !mutation.isPending;

  function handleSubmit(e: React.SyntheticEvent<HTMLFormElement>) {
    e.preventDefault();
    setError(null);
    mutation.mutate({ rule_title: title.trim(), category: effectiveCategory.trim(), content: content.trim() });
  }

  return (
    <>
      <div className="report-header">
        <div>
          <button
            type="button"
            className="back-btn"
            onClick={() => router.back()}
            aria-label="Back to rules"
          >
            ← Back
          </button>
          <h1>New Security Rule</h1>
          <p className="muted">
            Gemini embeds your rule automatically — it will be available for RAG retrieval immediately.
          </p>
        </div>
      </div>

      <div style={{ maxWidth: '720px' }}>
        <Card title="Rule details">
          <form onSubmit={handleSubmit} noValidate>
            <div className="field">
              <label className="label" htmlFor="rule-title">
                Rule title <span aria-hidden="true" style={{ color: 'var(--critical)' }}>*</span>
              </label>
              <input
                id="rule-title"
                className="input"
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                placeholder="e.g. Prevent SQL injection via raw queries"
                required
                autoFocus
              />
            </div>

            <div className="field">
              <label className="label" htmlFor="rule-category">
                Category <span aria-hidden="true" style={{ color: 'var(--critical)' }}>*</span>
              </label>
              <select
                id="rule-category"
                className="input"
                value={category}
                onChange={(e) => setCategory(e.target.value)}
              >
                {CATEGORIES.map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>
            </div>

            {category === 'Other' && (
              <div className="field">
                <label className="label" htmlFor="rule-category-custom">
                  Custom category <span aria-hidden="true" style={{ color: 'var(--critical)' }}>*</span>
                </label>
                <input
                  id="rule-category-custom"
                  className="input"
                  value={customCategory}
                  onChange={(e) => setCustomCategory(e.target.value)}
                  placeholder="Your custom category name"
                  required
                />
              </div>
            )}

            <div className="field">
              <label className="label" htmlFor="rule-content">
                Rule content <span aria-hidden="true" style={{ color: 'var(--critical)' }}>*</span>
              </label>
              <textarea
                id="rule-content"
                className="textarea"
                value={content}
                onChange={(e) => setContent(e.target.value)}
                placeholder={`Describe the security rule in plain language. Include:\n- What the vulnerability is\n- Example code that triggers it\n- How to fix it\n\nThe richer the description, the better the RAG retrieval accuracy.`}
                rows={10}
                required
              />
              <p className="muted" style={{ fontSize: '0.75rem', marginTop: '0.25rem' }}>
                {content.length} characters — richer descriptions improve RAG retrieval quality.
              </p>
            </div>

            {error && (
              <p
                role="alert"
                style={{ color: 'var(--critical)', fontSize: '0.85rem', marginBottom: '0.75rem' }}
              >
                {error}
              </p>
            )}

            <div style={{ display: 'flex', gap: '0.75rem', justifyContent: 'flex-end' }}>
              <Button variant="ghost" type="button" onClick={() => router.push('/rules')}>
                Cancel
              </Button>
              <Button variant="primary" type="submit" disabled={!canSubmit}>
                {mutation.isPending ? 'Saving…' : 'Save rule'}
              </Button>
            </div>
          </form>
        </Card>

        <div style={{ marginTop: '1rem' }}>
          <Card title="Tips for effective rules">
            <ul style={{ margin: 0, paddingLeft: '1.2rem', lineHeight: 1.7, color: 'var(--muted)', fontSize: '0.85rem' }}>
              <li>Start with the OWASP Top 10 category if applicable (A01–A10).</li>
              <li>Include a concrete bad-code example and the corrected version.</li>
              <li>Name specific functions, patterns, or libraries to watch for.</li>
              <li>The seed script already covers ~15 OWASP rules — avoid duplicates.</li>
              <li>Use &ldquo;Internal&rdquo; category for org-specific coding standards.</li>
            </ul>
          </Card>
        </div>
      </div>
    </>
  );
}
