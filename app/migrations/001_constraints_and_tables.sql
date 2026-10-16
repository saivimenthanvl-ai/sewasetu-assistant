-- Migration 001: Add missing constraints, indexes, draft table, documents table, idempotency table

-- 1. Partial unique index to strictly guarantee one active application per mobile
-- Applications in PENDING, APPROVED, or DEEMED_APPROVED are active.
CREATE UNIQUE INDEX IF NOT EXISTS idx_active_app_mobile
ON applications(mobile)
WHERE status IN ('PENDING', 'APPROVED', 'DEEMED_APPROVED');

-- 2. Unique constraint on application_no
CREATE UNIQUE INDEX IF NOT EXISTS idx_applications_app_no
ON applications(application_no);

-- 3. Draft applications table for citizens
CREATE TABLE IF NOT EXISTS citizen_drafts (
    mobile          VARCHAR(15) PRIMARY KEY,
    draft_data      JSONB,
    doc_ref         VARCHAR(100),
    version         INTEGER DEFAULT 1,
    updated_at      TIMESTAMP
);

-- 4. Document uploads table (tracks ownership, status, file metadata)
CREATE TABLE IF NOT EXISTS uploaded_documents (
    doc_ref         VARCHAR(100) PRIMARY KEY,
    mobile          VARCHAR(15) NOT NULL,
    original_name   VARCHAR(255),
    stored_path     VARCHAR(300) NOT NULL,
    file_size       INTEGER,
    mime_type       VARCHAR(100),
    created_at      TIMESTAMP,
    status          VARCHAR(20) DEFAULT 'ACTIVE'
);
CREATE INDEX IF NOT EXISTS idx_upload_docs_mobile ON uploaded_documents(mobile);

-- 5. Idempotency keys table to protect state-changing writes
CREATE TABLE IF NOT EXISTS idempotency_keys (
    idempotency_key VARCHAR(128) PRIMARY KEY,
    actor           VARCHAR(80) NOT NULL,
    action          VARCHAR(50) NOT NULL,
    request_hash    VARCHAR(64),
    response_json   TEXT,
    created_at      TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_idempotency_created ON idempotency_keys(created_at);
