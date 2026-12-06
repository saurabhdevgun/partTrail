-- Day 5: connecting QuickBooks Online.

-- One-time "state" values for the QuickBooks sign-in round trip. Each is tied to the person who
-- started it, lasts 10 minutes and works once, so nobody can trick a user into linking their
-- QuickBooks company to someone else's PartTrail account.
CREATE TABLE oauth_states (
    state_hash bytea PRIMARY KEY,
    tenant_id  uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    user_id    uuid NOT NULL,
    provider   text NOT NULL CHECK (provider IN ('quickbooks')),
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    used_at    timestamptz,
    FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX oauth_states_expiry ON oauth_states (expires_at);
ALTER TABLE oauth_states ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON oauth_states
    USING (tenant_id = current_tenant_id())
    WITH CHECK (tenant_id = current_tenant_id());
REVOKE ALL ON oauth_states FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON oauth_states TO parttrail_app;

ALTER TABLE qbo_connections
    ADD COLUMN company_name      text,
    ADD COLUMN connected_by      uuid,
    ADD COLUMN last_refreshed_at timestamptz;
