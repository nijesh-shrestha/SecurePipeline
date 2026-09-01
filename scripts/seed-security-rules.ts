/**
 * Seed security rules into pgvector with Gemini embeddings.
 *
 * Usage (from repo root):
 *   npx tsx scripts/seed-security-rules.ts
 *
 * Requires: GEMINI_API_KEY, DATABASE_URL env vars (or .env at repo root).
 * Source of truth: Database_Schema_and_Data_Model.md §2, API spec §3.1.
 */
import 'dotenv/config';
import { Client } from 'pg';
import { GoogleGenerativeAI } from '@google/generative-ai';

// ---------------------------------------------------------------------------
// Configuration
// ---------------------------------------------------------------------------
const DATABASE_URL =
  process.env.DATABASE_URL ??
  'postgresql://devsecops:devsecops_local@localhost:5432/devsecops_db';

const GEMINI_API_KEY = process.env.GEMINI_API_KEY ?? '';
if (!GEMINI_API_KEY) {
  console.error('GEMINI_API_KEY is required. Set it in .env or environment.');
  process.exit(1);
}

// ---------------------------------------------------------------------------
// Security rules — OWASP Top 10 (A01–A10) + 5 internal rules
// ---------------------------------------------------------------------------
const RULES: Array<{ rule_title: string; category: string; content: string }> = [
  // OWASP Top 10 — 2021
  {
    rule_title: 'A01: Broken Access Control',
    category: 'OWASP',
    content:
      'Detect unauthorized access to resources. Check for missing authorization checks, IDOR vulnerabilities, ' +
      'CORS misconfiguration, and privilege escalation. Ensure principle of least privilege is enforced. ' +
      'Look for endpoints that lack role-based access control (RBAC) or attribute-based access control (ABAC).',
  },
  {
    rule_title: 'A02: Cryptographic Failures',
    category: 'OWASP',
    content:
      'Identify weak or missing encryption. Flag use of deprecated algorithms (MD5, SHA1, DES, RC4), ' +
      'hardcoded keys/secrets, unencrypted sensitive data in transit or at rest, and improper certificate validation. ' +
      'Ensure TLS 1.2+ for all connections and AES-256 for data at rest.',
  },
  {
    rule_title: 'A03: Injection',
    category: 'OWASP',
    content:
      'Detect SQL injection, NoSQL injection, OS command injection, LDAP injection, and XSS. ' +
      'Flag string concatenation in queries, unsanitized user input in exec/system calls, ' +
      'and innerHTML/eval usage. Enforce parameterized queries and input validation.',
  },
  {
    rule_title: 'A04: Insecure Design',
    category: 'OWASP',
    content:
      'Flag architectural weaknesses: missing threat modeling, lack of defense-in-depth, ' +
      'insufficient rate limiting on sensitive operations, missing input validation at trust boundaries, ' +
      'and business logic flaws that allow bypassing intended workflows.',
  },
  {
    rule_title: 'A05: Security Misconfiguration',
    category: 'OWASP',
    content:
      'Detect default credentials, unnecessary features enabled, verbose error messages exposing internals, ' +
      'missing security headers (CSP, HSTS, X-Frame-Options), open cloud storage buckets, ' +
      'and directory listing enabled in production.',
  },
  {
    rule_title: 'A06: Vulnerable and Outdated Components',
    category: 'OWASP',
    content:
      'Flag dependencies with known CVEs, unused dependencies, and packages not updated in >6 months. ' +
      'Check for outdated Node.js, Python, or OS packages. Recommend scanning with Dependabot, Snyk, or Trivy.',
  },
  {
    rule_title: 'A07: Identification and Authentication Failures',
    category: 'OWASP',
    content:
      'Detect weak password policies, missing MFA, session fixation, credential stuffing vectors, ' +
      'improper session timeout, and JWT issues (none algorithm, missing expiration, weak signing key). ' +
      'Ensure secure cookie flags (HttpOnly, Secure, SameSite).',
  },
  {
    rule_title: 'A08: Software and Data Integrity Failures',
    category: 'OWASP',
    content:
      'Flag insecure deserialization, unsigned updates, CI/CD pipeline integrity gaps, ' +
      'auto-update without signature verification, and insecure object references. ' +
      'Ensure Subresource Integrity (SRI) for CDN resources and signed commits.',
  },
  {
    rule_title: 'A09: Security Logging and Monitoring Failures',
    category: 'OWASP',
    content:
      'Detect missing audit logs, sensitive data in logs (passwords, tokens, PII), ' +
      'lack of log integrity protection, and absence of alerting on security events. ' +
      'Ensure structured logging with trace_id correlation and log retention policies.',
  },
  {
    rule_title: 'A10: Server-Side Request Forgery (SSRF)',
    category: 'OWASP',
    content:
      'Flag user-controlled URLs used for server-side requests without validation. ' +
      'Check for internal network access from user input, file:// protocol handling, ' +
      'and DNS rebinding vectors. Enforce URL allowlists and network segmentation.',
  },

  // Internal rules
  {
    rule_title: 'Parameterized SQL Queries',
    category: 'Internal Policy',
    content:
      'All database queries MUST use parameterized statements (prepared statements). ' +
      'Flag any string interpolation or concatenation in SQL queries. ' +
      'Enforce use of ORM query builders or explicit parameter binding ($1, %s, :param).',
  },
  {
    rule_title: 'No Hardcoded Secrets',
    category: 'Internal Policy',
    content:
      'Detect hardcoded API keys, passwords, tokens, private keys, connection strings, ' +
      'and any sensitive credentials in source code. Flag patterns like: ' +
      'password=, secret=, api_key=, token=, BEGIN RSA PRIVATE KEY. ' +
      'Enforce use of environment variables or secret managers (Vault, AWS Secrets Manager).',
  },
  {
    rule_title: 'Input Validation and Sanitization',
    category: 'Internal Policy',
    content:
      'All external input (HTTP params, form fields, headers, file uploads) must be validated ' +
      'against a strict schema (Zod, Pydantic, JSON Schema). Flag missing validation, ' +
      'excessive trust in client-side validation, and unescaped output in templates.',
  },
  {
    rule_title: 'Secure HTTP Headers',
    category: 'Internal Policy',
    content:
      'Ensure all HTTP responses include security headers: Content-Security-Policy, ' +
      'Strict-Transport-Security (HSTS), X-Content-Type-Options: nosniff, ' +
      'X-Frame-Options: DENY, Referrer-Policy, and Permissions-Policy. ' +
      'Flag responses missing any of these headers.',
  },
  {
    rule_title: 'Dependency Scanning in CI',
    category: 'Internal Policy',
    content:
      'Every PR must pass automated dependency scanning before merge. ' +
      'Flag if CI pipeline lacks: npm audit, pip-audit, safety check, or Trivy container scan. ' +
      'Critical and high severity vulnerabilities must block the merge.',
  },
];

// ---------------------------------------------------------------------------
// Gemini embedding helper (text-embedding-004 → 768 dimensions)
// ---------------------------------------------------------------------------
async function generateEmbedding(
  genAI: GoogleGenerativeAI,
  text: string,
): Promise<number[]> {
  const model = genAI.getGenerativeModel({ model: 'text-embedding-004' });
  const result = await model.embedContent(text);
  return result.embedding.values;
}

// ---------------------------------------------------------------------------
// Main seed logic
// ---------------------------------------------------------------------------
async function seed(): Promise<void> {
  const genAI = new GoogleGenerativeAI(GEMINI_API_KEY);

  const client = new Client({ connectionString: DATABASE_URL });
  await client.connect();

  console.log(`\n🌱 Seeding ${RULES.length} security rules...\n`);

  for (let i = 0; i < RULES.length; i++) {
    const rule = RULES[i];
    const embedding = await generateEmbedding(genAI, rule.content);

    await client.query(
      `INSERT INTO security_rules (rule_title, category, content, embedding)
       VALUES ($1, $2, $3, $4::vector)
       ON CONFLICT (rule_title) DO UPDATE SET
         category = EXCLUDED.category,
         content = EXCLUDED.content,
         embedding = EXCLUDED.embedding,
         updated_at = CURRENT_TIMESTAMP`,
      [rule.rule_title, rule.category, rule.content, `[${embedding.join(',')}]`],
    );

    console.log(`  ✅ [${i + 1}/${RULES.length}] ${rule.rule_title}`);
  }

  // Verify
  const { rows } = await client.query('SELECT count(*) as total FROM security_rules');
  console.log(`\n🎉 Done — ${rows[0].total} rules in security_rules table.\n`);

  await client.end();
}

seed().catch((err) => {
  console.error('❌ Seed failed:', err);
  process.exit(1);
});
