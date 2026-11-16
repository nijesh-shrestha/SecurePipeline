import { NextResponse, type NextRequest } from 'next/server';
import { isValidToken, TOKEN_COOKIE } from '@/lib/auth';

const PUBLIC_PATHS = [
  '/login',
  '/api/auth/login',
  '/api/healthz',
  '/api/runtime-config',
];  

export function middleware(req: NextRequest) {
  const { pathname } = req.nextUrl;

  // Static assets and Next internals pass through.
  if (pathname.startsWith('/_next') || pathname.startsWith('/favicon')) {
    return NextResponse.next();
  }

  // Token cookie (shared secret), readable from the request headers.
  const token = req.cookies.get(TOKEN_COOKIE)?.value;

  if (PUBLIC_PATHS.some((p) => pathname === p || pathname.startsWith(`${p}/`))) {
    // Already authenticated users skip the login page.
    if (isValidToken(token) && pathname.startsWith('/login')) { 
      return NextResponse.redirect(new URL('/', req.url));
    }
    return NextResponse.next();
  }

  // Everything else requires a valid token.
  if (!isValidToken(token)) {
    const login = new URL('/login', req.url);
    login.searchParams.set('next', pathname);
    return NextResponse.redirect(login);
  }

  return NextResponse.next();
}

export const config = {
  matcher: ['/((?!_next/static|_next/image|favicon.ico).*)'],
};
