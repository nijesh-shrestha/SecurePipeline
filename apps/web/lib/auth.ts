/**
 * Shared-token authentication for the internal dashboard.
 *
 * Decision: per CLAUDE.md §Decision 6 (“Simple auth — NextAuth credentials or
 * shared token — internal-first, fast to stand up”), we use a shared token
 * (NEXTAUTH_SECRET). This is the same token the Express gateway's Socket.io
 * `/events` namespace already validates via `x-api-key`, so one login grants
 * both HTTP and realtime access with zero extra machinery.
 */
import { serverConfig } from './config';

export const TOKEN_COOKIE = 'sp_token';
const COOKIE_MAX_AGE = 60 * 60 * 12; // 12h

/** Compare a presented token against the shared secret (timing-safe-ish). */
export function isValidToken(token: string | undefined | null): boolean {
  if (!token || !serverConfig.nextAuthSecret) return false;
  if (token.length !== serverConfig.nextAuthSecret.length) return false;
  let diff = 0;
  for (let i = 0; i < token.length; i += 1) {
    diff |= token.charCodeAt(i) ^ serverConfig.nextAuthSecret.charCodeAt(i);
  }
  return diff === 0;
}

/** Set the shared-token session cookie. */
export function authCookie(overHttp: boolean): string {
  return [
    `${TOKEN_COOKIE}=${encodeURIComponent(serverConfig.nextAuthSecret)}`,
    'Path=/',
    `Max-Age=${COOKIE_MAX_AGE}`,
    overHttp ? 'HttpOnly' : '',
    process.env.NODE_ENV === 'production' ? 'Secure' : '',
    'SameSite=Lax',
  ]
    .filter(Boolean)
    .join('; ');
}

/** Clear the session cookie (logout). */
export function clearAuthCookie(): string {
  return `${TOKEN_COOKIE}=; Path=/; Max-Age=0; SameSite=Lax`;
}

/**
 * Client-side helper: read the shared token from the cookie so the Socket.io
 * handshake can present it as `apiKey`. The token cookie must be readable
 * (not HttpOnly) for this to work — see the login route for how it's set.
 */
export function getClientToken(): string {
  if (typeof document === 'undefined') return '';
  const match = document.cookie.match(new RegExp(`(?:^|; )${TOKEN_COOKIE}=([^;]*)`));
  return match ? decodeURIComponent(match[1]) : '';
}
