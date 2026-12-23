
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
    typeof body.password !== 'string' ||
    typeof body.display_name !== 'string'
  ) {
    return NextResponse.json({ error: 'invalid_request' }, { status: 400 });
  }

  try {
    const upstream = await fetch(
      `${serverConfig.agentServiceUrl}/api/v1/auth/register`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
        cache: 'no-store',
      },
    );

    const data = await upstream.json().catch(() => ({}));

    return NextResponse.json(
      data,
      { status: upstream.status },
    );
  } catch {
    return NextResponse.json(
      { error: 'authentication_service_unavailable' },
      { status: 503 },
    );
  }
}
