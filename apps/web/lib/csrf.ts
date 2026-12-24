export function hasValidOrigin(request: Request): boolean {
  const origin = request.headers.get('origin');
  const configuredOrigin = process.env.APP_ORIGIN;

  if (!origin || !configuredOrigin) {
    return false;
  }

  try {
    const expected = new URL(configuredOrigin);
    if (!['http:', 'https:'].includes(expected.protocol)) {
      return false;
    }
    const received = new URL(origin);

    if (expected.origin !== configuredOrigin) {
      return false;
    }

    // Origin headers must contain only scheme + host + port.
    if (received.origin !== origin) {
      return false;
    }

    return received.origin === expected.origin;
  } catch {
    return false;
  }
}