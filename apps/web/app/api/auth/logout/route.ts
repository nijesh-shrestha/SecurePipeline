
import { NextRequest, NextResponse } from 'next/server';
import { serverConfig } from '@/lib/config';
import { clearAuthCookie } from '@/lib/auth';
import { hasValidOrigin } from '@/lib/csrf';

export async function POST(req: NextRequest) {
  if (!hasValidOrigin(req)) {
    return NextResponse.json(
      { error: 'invalid_origin' },
      { status: 403 },
    );
  }
  const cookie = req.headers.get('cookie') ?? '';

  try {
    const upstream = await fetch(
      `${serverConfig.agentServiceUrl}/api/v1/auth/logout`,
      {
        method: 'POST',
        headers: { Cookie: cookie },
        cache: 'no-store',
      },
    );

    const response = NextResponse.json({ ok: true });
    response.headers.set(
      'Set-Cookie',
      upstream.headers.get('set-cookie') ?? clearAuthCookie(),
    );
    return response;
  } catch {
    const response = NextResponse.json({ ok: true });
    response.headers.set('Set-Cookie', clearAuthCookie());
    return response;
  }
}
