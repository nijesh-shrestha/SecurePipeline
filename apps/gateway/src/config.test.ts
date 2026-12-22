describe('production configuration secrets', () => {
  const originalNodeEnv = process.env.NODE_ENV;
  const originalWebhookSecret = process.env.GITHUB_WEBHOOK_SECRET;
  const originalRedisUrl = process.env.REDIS_URL;
  const originalRedisUsername = process.env.REDIS_USERNAME;
  const originalRedisPassword = process.env.REDIS_PASSWORD;

  afterEach(() => {
    if (originalNodeEnv === undefined) {
      delete process.env.NODE_ENV;
    } else {
      process.env.NODE_ENV = originalNodeEnv;
    }

    if (originalWebhookSecret === undefined) {
      delete process.env.GITHUB_WEBHOOK_SECRET;
    } else {
      process.env.GITHUB_WEBHOOK_SECRET = originalWebhookSecret;
    }

    if (originalRedisUrl === undefined) {
      delete process.env.REDIS_URL;
    } else {
      process.env.REDIS_URL = originalRedisUrl;
    }

    if (originalRedisUsername === undefined) {
      delete process.env.REDIS_USERNAME;
    } else {
      process.env.REDIS_USERNAME = originalRedisUsername;
    }

    if (originalRedisPassword === undefined) {
      delete process.env.REDIS_PASSWORD;
    } else {
      process.env.REDIS_PASSWORD = originalRedisPassword;
    }

    jest.resetModules();
  });

  it('rejects a missing webhook secret in production', () => {
    process.env.NODE_ENV = 'production';
    process.env.GITHUB_WEBHOOK_SECRET = '';
    process.env.REDIS_URL = '';

    expect(() => {
      jest.isolateModules(() => {
        jest.requireActual('./config');
      });
    }).toThrow('GITHUB_WEBHOOK_SECRET must be set in production');
  });

  it('rejects a missing Redis URL in production', () => {
    process.env.NODE_ENV = 'production';
    process.env.GITHUB_WEBHOOK_SECRET = 'synthetic-test-secret';
    process.env.REDIS_URL = '';

    expect(() => {
      jest.isolateModules(() => {
        jest.requireActual('./config');
      });
    }).toThrow('REDIS_URL must be set in production');
  });

  it('loads the gateway-specific Redis ACL credentials', () => {
    process.env.NODE_ENV = 'development';
    process.env.REDIS_USERNAME = 'gateway';
    process.env.REDIS_PASSWORD = 'synthetic-gateway-test-password';

    jest.isolateModules(() => {
      const { config } = jest.requireActual<typeof import('./config')>('./config');
      expect(config.redisUsername).toBe('gateway');
      expect(config.redisPassword).toBe('synthetic-gateway-test-password');
    });
  });
});
