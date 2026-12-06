DELETE FROM qbo_connections;

DROP FUNCTION tenant_id_for_realm(bytea);

ALTER TABLE qbo_connections
    DROP COLUMN disconnected_at,
    DROP COLUMN realm_hash,
    DROP COLUMN realm_id_enc,
    ADD COLUMN realm_id text NOT NULL UNIQUE;

CREATE FUNCTION tenant_id_for_realm(p_realm_id text) RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = public, pg_temp
    AS $$
        SELECT c.tenant_id
        FROM qbo_connections c
        JOIN tenants t ON t.id = c.tenant_id
        WHERE c.realm_id = p_realm_id AND t.status = 'active'
    $$;

REVOKE ALL ON FUNCTION tenant_id_for_realm(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION tenant_id_for_realm(text) TO parttrail_app;
