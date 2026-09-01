-- SecurePipeline database bootstrap
-- Source of truth: Database_Schema_and_Data_Model.md §2
-- Mounted into postgres via docker-entrypoint-initdb.d (runs once on a fresh volume).
-- The agent-service also re-runs this file on boot if tables are missing (idempotent).

-- Enable extensions
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS vector;

-- 1. Repositories
CREATE TABLE IF NOT EXISTS repositories (
    id SERIAL PRIMARY KEY,
    github_repo_id BIGINT UNIQUE NOT NULL,
    full_name VARCHAR(255) NOT NULL,               -- e.g. "enterprise/payment-service"
    default_branch VARCHAR(100) DEFAULT 'main',
    is_active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- 2. Security Rules (RAG / vector store)
CREATE TABLE IF NOT EXISTS security_rules (
    id SERIAL PRIMARY KEY,
    rule_title VARCHAR(255) NOT NULL,
    category VARCHAR(100) NOT NULL,                -- e.g. "OWASP", "Secrets", "Custom Policy"
    content TEXT NOT NULL,
    embedding VECTOR(768),                         -- Gemini text-embedding-004
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- HNSW vector index for fast cosine similarity (matching DB spec §2)
CREATE INDEX IF NOT EXISTS idx_security_rules_embedding
    ON security_rules
    USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

-- 3. Review Reports
CREATE TABLE IF NOT EXISTS review_reports (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    repo_id INT REFERENCES repositories(id) ON DELETE CASCADE,
    pr_number INT NOT NULL,
    commit_sha VARCHAR(40) NOT NULL,
    status VARCHAR(50) DEFAULT 'PENDING',          -- PENDING, IN_PROGRESS, COMPLETED, FAILED
    vulnerabilities JSONB DEFAULT '[]'::jsonb,
    performance_issues JSONB DEFAULT '[]'::jsonb,
    generated_tests TEXT,
    diff TEXT,                                     -- raw PR diff captured at scan time
    execution_time_ms INT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_review_reports_repo_pr ON review_reports(repo_id, pr_number);
CREATE INDEX IF NOT EXISTS idx_review_reports_commit ON review_reports(commit_sha);

-- Idempotent migration for volumes created before the diff column existed.
ALTER TABLE review_reports ADD COLUMN IF NOT EXISTS diff TEXT;