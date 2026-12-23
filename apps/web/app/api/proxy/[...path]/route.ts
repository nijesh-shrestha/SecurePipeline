import { NextRequest, NextResponse } from 'next/server';
import { SESSION_COOKIE_NAME } from '@/lib/auth';
import { serverConfig } from '@/lib/config';
import { hasValidOrigin } from '@/lib/csrf';

/**
 * Generic reverse proxy to the backend services.
 *
 * Browser <-> backend is otherwise blocked by CORS (the gateway/agent service
 * are separate origins). Route handlers like this one forward requests
 * server-side, so the dashboard never needs to enable CORS on the services.
 *
 *   GET/POST /api/proxy/agent/api/v1/...  ->  agent-service
 *   GET/POST /api/proxy/gateway/...        ->  gateway
 */
const SERVICES: Record<string, string> = {
  agent: serverConfig.agentServiceUrl,
  gateway: serverConfig.gatewayUrl,
};

export async function GET(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }) {
  return handle(req, ctx);
}

export async function POST(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }) {
  return handle(req, ctx);
}

async function handle(req: NextRequest, ctx: { params: Promise<{ path: string[] }> }) {
  if (req.method === 'POST' && !hasValidOrigin(req)) {
    return NextResponse.json({ error: 'invalid_origin' }, { status: 403 });
  }

  const { path } = await ctx.params;
  const [svc, ...rest] = path;
  const base = SERVICES[svc];
  if (!base) {
    return NextResponse.json({ error: `unknown service: ${svc}` }, { status: 400 });
  }

  const url = new URL(req.nextUrl);
  const target = `${base}/${rest.join('/')}?${url.searchParams.toString()}`;

  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
  };
  const sessionToken =
    svc === 'agent' ? req.cookies.get(SESSION_COOKIE_NAME)?.value : undefined;
  if (sessionToken) {
    headers.Cookie = `${SESSION_COOKIE_NAME}=${sessionToken}`;
  }

  const init: RequestInit = {
    method: req.method,
    headers,
    cache: 'no-store',
  };
  if (req.method === 'POST' || req.method === 'PUT' || req.method === 'PATCH') {
    init.body = await req.text();
  }

  try {
    const upstream = await fetch(target, init);
    const text = await upstream.text();
    return new NextResponse(text, {
      status: upstream.status,
      headers: { 'Content-Type': upstream.headers.get('content-type') ?? 'application/json' },
    });
  } catch {
    return NextResponse.json({ error: 'backend_unreachable' }, { status: 502 });
  }
}
