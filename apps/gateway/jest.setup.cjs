// Set deterministic env vars before any module is loaded.
process.env.GITHUB_WEBHOOK_SECRET = 'test-secret';
process.env.NEXTAUTH_SECRET = 'test-nextauth-secret';
process.env.REDIS_URL = 'redis://localhost:6379/15';
