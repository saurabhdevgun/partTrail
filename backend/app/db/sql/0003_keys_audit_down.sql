DROP TABLE IF EXISTS audit_anchors;
DROP TRIGGER IF EXISTS audit_log_chain ON audit_log;
DROP FUNCTION IF EXISTS audit_log_chain();
DROP INDEX IF EXISTS audit_log_tenant_seq;
ALTER TABLE audit_log ALTER COLUMN hash DROP NOT NULL;
ALTER TABLE audit_log DROP COLUMN IF EXISTS seq;
DROP FUNCTION IF EXISTS audit_digest(bytea, bigint, uuid, uuid, text, text, text, timestamptz,
    inet, jsonb);
DROP TABLE IF EXISTS tenant_keys;
CREATE OR REPLACE FUNCTION forbid_audit_change() RETURNS trigger
    LANGUAGE plpgsql
    AS $$ BEGIN RAISE EXCEPTION 'audit_log is append-only'; END $$;
