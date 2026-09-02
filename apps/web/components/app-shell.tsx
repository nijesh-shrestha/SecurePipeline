'use client';

import { useRouter } from 'next/navigation';
import { type ReactNode } from 'react';
import { Sidebar } from './sidebar';
import { StatusBar } from './status-bar';

export function AppShell({ children }: { children: ReactNode }) {
  const router = useRouter();

  async function logout() {
    await fetch('/api/auth/logout', { method: 'POST' });
    router.replace('/login');
    router.refresh();
  }

  return (
    <div className="app">
      <Sidebar />
      <div className="main-col">
        <header className="topbar">
          <div className="topbar-title">DevSecOps Console</div>
          <button className="btn btn-ghost" onClick={logout}>
            Sign out
          </button>
        </header>
        <main className="main">{children}</main>
        <StatusBar />
      </div>
    </div>
  );
}
