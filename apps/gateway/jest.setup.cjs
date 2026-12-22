// Set deterministic env vars before any module is loaded.
process.env.GITHUB_WEBHOOK_SECRET = 'test-secret';
process.env.REDIS_URL = process.env.TEST_REDIS_URL ?? 'redis://localhost:6379/15';
