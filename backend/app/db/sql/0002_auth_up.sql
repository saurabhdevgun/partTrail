-- Day 3: login, sessions, 2FA, invites.

ALTER TABLE users
    ADD COLUMN totp_enabled       boolean NOT NULL DEFAULT false,
    ADD COLUMN totp_last_step     bigint,
    ADD COLUMN failed_login_count integer NOT NULL DEFAULT 0,
    ADD COLUMN locked_until       timestamptz,
    ADD COLUMN last_login_at      timestamptz;

-- complete: fully signed in. pending: password ok, waiting for the 2FA code.
-- setup_required: signed in, but must turn on 2FA before doing anything else.
CREATE TYPE mfa_state AS ENUM ('complete', 'pending', 'setup_required');

-- Only a hash of the session token is stored, so a database leak does not leak live sessions.
CREATE TABLE sessions (
    id_hash      bytea PRIMARY KEY,
    tenant_id    uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    user_id      uuid NOT NULL,
    csrf_hash    bytea NOT NULL,
    mfa_state    mfa_state NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    last_seen_at timestamptz NOT NULL DEFAULT now(),
    expires_at   timestamptz NOT NULL,
    ip           inet,
    user_agent   text,
    FOREIGN KEY (tenant_id, user_id) REFERENCES users (tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX sessions_user ON sessions (tenant_id, user_id);
CREATE INDEX sessions_expiry ON sessions (expires_at);

CREATE TABLE invites (
    token_hash bytea PRIMARY KEY,
    tenant_id  uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    email      citext NOT NULL CHECK (email ~ '^[^@\s]+@[^@\s]+\.[^@\s]+$'),
    role       user_role NOT NULL,
    invited_by uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    used_at    timestamptz,
    FOREIGN KEY (tenant_id, invited_by) REFERENCES users (tenant_id, id)
        ON DELETE SET NULL (invited_by)
);
CREATE INDEX invites_email ON invites (tenant_id, email);

DO $$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['sessions', 'invites'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format(
            'CREATE POLICY tenant_isolation ON %I '
            'USING (tenant_id = current_tenant_id()) '
            'WITH CHECK (tenant_id = current_tenant_id())',
            t
        );
    END LOOP;
END
$$;

REVOKE ALL ON sessions, invites FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON sessions, invites TO parttrail_app;
