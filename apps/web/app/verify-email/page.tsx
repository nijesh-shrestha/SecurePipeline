
'use client';

import { useSearchParams } from 'next/navigation';
import { Suspense, useEffect, useState } from 'react';

function VerifyEmailContent() {
  const params = useSearchParams();
  const [message, setMessage] = useState('Verifying your email…');

  useEffect(() => {
    const token = params.get('token');

    if (!token) {
      setMessage('Verification token is missing.');
      return;
    }

    fetch('/api/auth/verify-email', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token }),
    })
      .then(async (res) => {
        const data = await res.json();
        setMessage(
          res.ok
            ? 'Email verified successfully. You can now sign in.'
            : data.detail ?? 'Verification failed or the link has expired.',
        );
      })
      .catch(() => setMessage('Unable to contact the authentication service.'));
  }, [params]);

  return (
    <main className="login">
      <div className="login-card">
        <div className="login-logo">◇ SecurePipeline</div>
        <h1 className="login-h">Email verification</h1>
        <p className="login-p">{message}</p>
        <a href="/login">Go to sign in</a>
      </div>
    </main>
  );
}

export default function VerifyEmailPage() {
  return (
    <Suspense fallback={<main className="login" />}>
      <VerifyEmailContent />
    </Suspense>
  );
}
