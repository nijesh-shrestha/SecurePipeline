'use client';

import { useState } from 'react';
import { RuleTable, RuleEditorModal } from '@/components/rule-components';
import { RAGSearchTester } from '@/components/rag-search-tester';

export default function RulesPage() {
  const [showModal, setShowModal] = useState(false);

  return (
    <>
      <div className="report-header">
        <h1>Security Rules</h1>
        <p className="muted">OWASP + custom rules stored in pgvector. Used by the RAG retrieval step.</p>
      </div>

      <div className="dash-cols">
        <div>
          <RuleTable onAdd={() => setShowModal(true)} />
        </div>
        <div>
          <RAGSearchTester />
        </div>
      </div>

      {showModal && <RuleEditorModal onClose={() => setShowModal(false)} />}
    </>
  );
}
