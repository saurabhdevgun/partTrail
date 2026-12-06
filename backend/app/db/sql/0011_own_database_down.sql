CREATE FUNCTION tenant_id_for_slug(p_slug text) RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = public, pg_temp
    AS $$ SELECT id FROM tenants WHERE slug = lower(p_slug) AND status = 'active' $$;
REVOKE ALL ON FUNCTION tenant_id_for_slug(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION tenant_id_for_slug(text) TO parttrail_app;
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
