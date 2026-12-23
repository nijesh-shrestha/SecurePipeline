
import { NextRequest, NextResponse } from 'next/server';
import { serverConfig } from '@/lib/config';
import { hasValidOrigin } from '@/lib/csrf';

export async function POST(req: NextRequest) {
  if (!hasValidOrigin(req)) {
    return NextResponse.json(
      { error: 'invalid_origin' },
      { status: 403 },
    );
  }
  const body = await req.json().catch(() => null);

  if (
    !body ||
    typeof body.email !== 'string' ||
    typeof body.password !== 'string'
  ) {
    return NextResponse.json({ error: 'invalid_request' }, { status: 400 });
  }

  try {
    const upstream = await fetch(
      `${serverConfig.agentServiceUrl}/api/v1/auth/login`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
        cache: 'no-store',
      },
    );

    if (!upstream.ok) {
      return NextResponse.json(
        { error: 'invalid_credentials' },
        { status: upstream.status === 401 ? 401 : 503 },
      );
    }

    const sessionCookie = upstream.headers.get('set-cookie');

    if (!sessionCookie) {
      return NextResponse.json(
        { error: 'session_creation_failed' },
        { status: 502 },
      );
    }

    const response = NextResponse.json({ ok: true });
    response.headers.set('Set-Cookie', sessionCookie);
    return response;
  } catch {
    return NextResponse.json(
      { error: 'authentication_service_unavailable' },
      { status: 503 },
    );
  }
}
