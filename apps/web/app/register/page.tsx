
'use client';

import { useState } from 'react';

export default function RegisterPage() {
  const [displayName, setDisplayName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setMessage('');

    try {
      const res = await fetch('/api/auth/register', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          display_name: displayName,
          email,
          password,
        }),
      });

      const data = await res.json();

      setMessage(
        res.ok
          ? data.message ?? 'Check your email for the verification link.'
          : data.detail ?? data.error ?? 'Registration failed.',
      );
    } catch {
      setMessage('Authentication service unavailable.');
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="login">
      <form className="login-card" onSubmit={submit}>
        <div className="login-logo">◇ SecurePipeline</div>
        <h1 className="login-h">Create account</h1>
        <p className="login-p">Register for the DevSecOps Console.</p>

        <label className="field">
          <span className="label">Display name</span>
          <input className="input" value={displayName}
            onChange={(e) => setDisplayName(e.target.value)}
            autoComplete="name" required />
        </label>

        <label className="field">
          <span className="label">Email</span>
          <input className="input" type="email" value={email}
            onChange={(e) => setEmail(e.target.value)}
            autoComplete="email" required />
        </label>

        <label className="field">
          <span className="label">Password</span>
          <input className="input" type="password" value={password}
            onChange={(e) => setPassword(e.target.value)}
            minLength={12} maxLength={128}
            autoComplete="new-password" required />
        </label>

        {message && <p className="login-error">{message}</p>}

        <button className="btn btn-primary login-btn" disabled={busy}>
          {busy ? 'Creating account…' : 'Create account'}
        </button>

        <p className="login-p"><a href="/login">Back to sign in</a></p>
      </form>
    </main>
  );
}
