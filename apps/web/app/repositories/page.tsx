import { Suspense } from 'react';
import { RepositoryList } from '@/components/repository-list';

export const metadata = { title: 'Repositories — SecurePipeline' };

export default function RepositoriesPage() {
  return (
    <>
      <div className="report-header">
        <h1>Repositories</h1>
        <p className="muted">All repos connected via the GitHub App installation.</p>
      </div>
      <Suspense fallback={null}>
        <RepositoryList />
      </Suspense>
    </>
  );
}
