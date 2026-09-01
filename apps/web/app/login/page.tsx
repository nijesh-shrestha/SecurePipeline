'use client';

import { useRouter, useSearchParams } from 'next/navigation';
import { Suspense, useState } from 'react';

function LoginForm() {
  const router = useRouter();
  const params = useSearchParams();
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    const res = await fetch('/api/auth/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ password }),
    });
    if (res.ok) {
      const next = params.get('next') ?? '/';
      router.replace(next.startsWith('/') ? next : '/');
      router.refresh();
    } else {
      setError('Invalid token. Check the shared NEXTAUTH_SECRET.');
      setBusy(false);
    }
  }

  return (
    <form className="login-card" onSubmit={submit}>
      <div className="login-logo">◇ SecurePipeline</div>
      <h1 className="login-h">DevSecOps Console</h1>
      <p className="login-p">Internal dashboard — sign in with the shared access token.</p>
      <label className="field">
        <span className="label">Access token</span>
        <input
          className="input"
          type="password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          placeholder="••••••••••••"
          autoFocus
          required
        />
      </label>
      {error && <p className="login-error">{error}</p>}
      <button className="btn btn-primary login-btn" type="submit" disabled={busy}>
        {busy ? 'Signing in…' : 'Sign in'}
      </button>
    </form>
  );
}

export default function LoginPage() {
  return (
    <main className="login">
      <Suspense fallback={null}>
        <LoginForm />
      </Suspense>
    </main>
  );
}
