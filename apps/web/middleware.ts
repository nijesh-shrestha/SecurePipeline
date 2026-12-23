
import { NextResponse, type NextRequest } from 'next/server';
import { validateSession } from '@/lib/auth';
import { SESSION_COOKIE_NAME } from '@/lib/auth';

const PUBLIC_PATHS = [
  '/login',
  '/register',
  '/verify-email',
  '/api/auth/login',
  '/api/auth/register',
  '/api/auth/verify-email',
  '/api/auth/logout',
  '/api/healthz',
  '/api/runtime-config',
];

export async function middleware(req: NextRequest) {
  const { pathname } = req.nextUrl;

  const isPublic = PUBLIC_PATHS.some(
    (path) => pathname === path || pathname.startsWith(`${path}/`),
  );

  const cookie = req.cookies.get(SESSION_COOKIE_NAME)?.value;
  const authenticated = cookie
    ? await validateSession(`${SESSION_COOKIE_NAME}=${cookie}`)
    : false;

  if (isPublic) {
    if (authenticated && ['/login', '/register'].includes(pathname)) {
      return NextResponse.redirect(new URL('/', req.url));
    }

    return NextResponse.next();
  }

  if (!authenticated) {
    const login = new URL('/login', req.url);
    login.searchParams.set('next', pathname);
    return NextResponse.redirect(login);
  }

  return NextResponse.next();
}

export const config = {
  matcher: ['/((?!_next/static|_next/image|favicon.ico).*)'],
};
