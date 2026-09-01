import { NextRequest, NextResponse } from 'next/server';
import { authCookie, isValidToken } from '@/lib/auth';

export async function POST(req: NextRequest) {
  const { password } = (await req.json().catch(() => ({}))) as { password?: string };
  if (!isValidToken(password)) {
    return NextResponse.json({ error: 'invalid_credentials' }, { status: 401 });
  }
  // Readable (non-HttpOnly) so the browser can present the same token to the
  // Socket.io handshake as `apiKey`. Internal-first shared-token model.
  const res = NextResponse.json({ ok: true });
  res.headers.set('Set-Cookie', authCookie(false));
  return res;
}
