-- 001_auth_and_authorization.sql
-- The migration runner owns the transaction and schema_migrations record.

-- 1. SecurePipeline users
CREATE TABLE IF NOT EXISTS users (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email             VARCHAR(320),
    display_name      VARCHAR(255),
    platform_role     VARCHAR(20) NOT NULL DEFAULT 'member'
                      CHECK (platform_role IN ('admin', 'member')),
    email_verified_at TIMESTAMPTZ,
    is_active         BOOLEAN NOT NULL DEFAULT TRUE,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_users_email_lower
    ON users (LOWER(email))
    WHERE email IS NOT NULL;

-- 2. External login identities (GitHub OAuth)
CREATE TABLE IF NOT EXISTS auth_accounts (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id           UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    provider          VARCHAR(30) NOT NULL,
    provider_user_id  VARCHAR(255) NOT NULL,
    provider_email    VARCHAR(320),
    created_at        TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_auth_accounts_provider_identity
        UNIQUE (provider, provider_user_id),
    CONSTRAINT uq_auth_accounts_user_provider
        UNIQUE (user_id, provider)
);

-- 3. Email/password credentials. Store Argon2id hashes, never plaintext.
CREATE TABLE IF NOT EXISTS password_credentials (
    user_id       UUID PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    password_hash TEXT NOT NULL,
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 4. Opaque server-side sessions. Store SHA-256 hex digests, not raw tokens.
CREATE TABLE IF NOT EXISTS sessions (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id      UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash   CHAR(64) NOT NULL UNIQUE
                 CHECK (token_hash ~ '^[0-9a-f]{64}$'),
    expires_at   TIMESTAMPTZ NOT NULL,
    revoked_at   TIMESTAMPTZ,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_seen_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_sessions_user
    ON sessions (user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_expiry
    ON sessions (expires_at);

-- 5. Single-use email-verification and password-reset tokens.
CREATE TABLE IF NOT EXISTS user_tokens (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id      UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash   CHAR(64) NOT NULL UNIQUE
                 CHECK (token_hash ~ '^[0-9a-f]{64}$'),
    purpose      VARCHAR(30) NOT NULL
                 CHECK (purpose IN ('email_verification', 'password_reset')),
    expires_at   TIMESTAMPTZ NOT NULL,
    consumed_at  TIMESTAMPTZ,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_user_tokens_user_purpose
    ON user_tokens (user_id, purpose);

-- 6. One-time platform bootstrap marker.
CREATE TABLE IF NOT EXISTS platform_settings (
    key        VARCHAR(100) PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 7. GitHub App installation that owns each repository.
-- Existing rows remain NULL until their installation is identified safely.
ALTER TABLE repositories
    ADD COLUMN IF NOT EXISTS installation_id BIGINT;

CREATE INDEX IF NOT EXISTS idx_repositories_installation
    ON repositories (installation_id);

-- 8. Server-enforced repository membership.
CREATE TABLE IF NOT EXISTS repository_memberships (
    user_id       UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    repository_id INT NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
    role          VARCHAR(20) NOT NULL
                  CHECK (role IN ('admin', 'reviewer', 'viewer')),
    granted_by    UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, repository_id)
);

CREATE INDEX IF NOT EXISTS idx_repository_memberships_repository
    ON repository_memberships (repository_id);

-- Required by db.create_report() for PR commit deduplication.
CREATE UNIQUE INDEX IF NOT EXISTS uq_review_reports_repo_pr_commit
    ON review_reports (repo_id, pr_number, commit_sha);