/**
 * Shared ioredis client for the gateway.
 * `lazyConnect` keeps the process bootable even when Redis is starting;
 * readiness checks drive the actual connect.
 */
import Redis from 'ioredis';
import { config } from './config';

export const redis = new Redis(config.redisUrl, {
  username: config.redisUsername,
  password: config.redisPassword,
  lazyConnect: true,
  maxRetriesPerRequest: 2,
  connectTimeout: 5000,
  commandTimeout: config.redisCommandTimeoutMs,
  enableReadyCheck: false,
  // Avoid running or resending commands after their caller has timed out.
  enableOfflineQueue: false,
  autoResendUnfulfilledCommands: false,
});