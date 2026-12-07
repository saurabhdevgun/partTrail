ALTER TABLE documents
    DROP CONSTRAINT documents_draft_kind,
    DROP COLUMN draft_kind, DROP COLUMN draft_enc, DROP COLUMN post_status,
    DROP COLUMN request_id, DROP COLUMN qbo_type, DROP COLUMN qbo_ids, DROP COLUMN posted_at,
    DROP COLUMN posted_by, DROP COLUMN post_error;
DROP TABLE IF EXISTS tax_codes;
DROP TABLE IF EXISTS accounts;
