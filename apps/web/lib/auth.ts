
import { serverConfig } from './config';

export const SESSION_COOKIE_NAME = 'securepipeline_session';

export function clearAuthCookie(): string {
  const secure = process.env.NODE_ENV === 'production' ? '; Secure' : '';

  return `${SESSION_COOKIE_NAME}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax${secure}`;
}

export async function validateSession(cookieHeader: string): Promise<boolean> {
  if (!cookieHeader) return false;

  try {
    const response = await fetch(
      `${serverConfig.agentServiceUrl}/api/v1/auth/me`,
      {
        method: 'GET',
        headers: { Cookie: cookieHeader },
        cache: 'no-store',
      },
    );

    return response.ok;
  } catch {
    return false;
  }
}
