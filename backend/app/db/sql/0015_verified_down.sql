DROP INDEX IF EXISTS documents_unverified;
ALTER TABLE documents
    DROP COLUMN verify_note, DROP COLUMN verified_at, DROP COLUMN verify_digest;
