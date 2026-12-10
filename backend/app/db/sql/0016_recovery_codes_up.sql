-- One-time recovery codes: a way back in when someone loses the phone with their authenticator
-- app. Only a hash of each code is kept (with the user's id, so one table of hashes can't be
-- reused across people); a code is deleted when used, and all of them when 2FA is reset.
CREATE TABLE recovery_codes (
    code_hash  bytea PRIMARY KEY,
    tenant_id  uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    user_id    uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX recovery_codes_user ON recovery_codes (tenant_id, user_id);

ALTER TABLE recovery_codes ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON recovery_codes
    USING (tenant_id = current_tenant_id())
    WITH CHECK (tenant_id = current_tenant_id());
REVOKE ALL ON recovery_codes FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON recovery_codes TO parttrail_app;
