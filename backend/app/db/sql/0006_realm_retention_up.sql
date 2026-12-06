-- Intuit's security requirements, part 1: the QuickBooks company id (realmId) is encrypted at
-- rest like the tokens. Lookups (webhooks, one-company-one-account) use a keyed fingerprint.
-- Before launch there are only sandbox connections: they are dropped here and reconnected.
DELETE FROM qbo_connections;

ALTER TABLE qbo_connections
    DROP COLUMN realm_id,
    ADD COLUMN realm_id_enc    bytea NOT NULL,
    ADD COLUMN realm_hash      bytea NOT NULL UNIQUE CHECK (length(realm_hash) = 32),
-- Part 2: data copied from QuickBooks is deleted 30 days after disconnecting (or sooner, on
-- request). This records when the clock started; reconnecting stops it.
    ADD COLUMN disconnected_at timestamptz;

DROP FUNCTION tenant_id_for_realm(text);

CREATE FUNCTION tenant_id_for_realm(p_realm_hash bytea) RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = public, pg_temp
    AS $$
        SELECT c.tenant_id
        FROM qbo_connections c
        JOIN tenants t ON t.id = c.tenant_id
        WHERE c.realm_hash = p_realm_hash AND t.status = 'active'
    $$;

REVOKE ALL ON FUNCTION tenant_id_for_realm(bytea) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION tenant_id_for_realm(bytea) TO parttrail_app;
