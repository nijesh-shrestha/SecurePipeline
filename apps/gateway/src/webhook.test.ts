import crypto from 'node:crypto';
import { verifyGitHubSignature } from './webhook';

describe('verifyGitHubSignature', () => {
  const secret = 'test-webhook-secret';
  const payload = Buffer.from(
    JSON.stringify({ action: 'opened', number: 42, repository: { id: 1 } }),
  );

  function sign(p: Buffer, s: string): string {
    return `sha256=${crypto.createHmac('sha256', s).update(p).digest('hex')}`;
  }

  it('accepts a valid signature', () => {
    const sig = sign(payload, secret);
    expect(verifyGitHubSignature(payload, sig, secret)).toBe(true);
  });

  it('rejects a tampered payload', () => {
    const sig = sign(payload, secret);
    const tampered = Buffer.from(JSON.stringify({ action: 'opened', number: 999 }));
    expect(verifyGitHubSignature(tampered, sig, secret)).toBe(false);
  });

  it('rejects a signature from a different secret', () => {
    const sig = sign(payload, 'wrong-secret');
    expect(verifyGitHubSignature(payload, sig, secret)).toBe(false);
  });

  it('rejects a missing signature', () => {
    expect(verifyGitHubSignature(payload, undefined, secret)).toBe(false);
  });

  it('rejects a non-sha256 or malformed signature without throwing', () => {
    expect(verifyGitHubSignature(payload, 'nope', secret)).toBe(false);
  });

  it('rejects an empty secret', () => {
    const sig = sign(payload, '');
    expect(verifyGitHubSignature(payload, sig, '')).toBe(false);
  });

  it('rejects an incorrectly formatted signature', () => {
    expect(verifyGitHubSignature(payload, 'SHA256=abcd', secret)).toBe(false);
  });

  it('rejects a signature with an incorrect digest length', () => {
    expect(verifyGitHubSignature(payload, 'sha256=abcd', secret)).toBe(false);
  });
});
