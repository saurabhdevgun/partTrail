-- Day 4: per-company encryption keys and a tamper-evident audit log.

-- Wrapped company data keys (ML-KEM-768 inside the root key). Rows are never changed: rotation
-- adds a new version, and old versions stay so older values can still be opened.
CREATE TABLE tenant_keys (
    tenant_id   uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    version     integer NOT NULL CHECK (version > 0),
    wrapped_key bytea NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, version)
);
ALTER TABLE tenant_keys ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON tenant_keys
    USING (tenant_id = current_tenant_id())
    WITH CHECK (tenant_id = current_tenant_id());
REVOKE ALL ON tenant_keys FROM PUBLIC;
GRANT SELECT, INSERT ON tenant_keys TO parttrail_app;

-- Append-only guard, now shared by several tables.
CREATE OR REPLACE FUNCTION forbid_audit_change() RETURNS trigger
    LANGUAGE plpgsql
    AS $$ BEGIN RAISE EXCEPTION '% is append-only', TG_TABLE_NAME; END $$;

CREATE TRIGGER tenant_keys_append_only
    BEFORE UPDATE OR DELETE ON tenant_keys
    FOR EACH ROW EXECUTE FUNCTION forbid_audit_change();

-- ---------------------------------------------------------------------------------------------
-- Audit hash chain. Each company's entries are numbered 1, 2, 3, ... and every entry's hash
-- covers its content and the previous entry's hash. Editing, deleting or reordering any entry
-- breaks every hash after it.
-- ---------------------------------------------------------------------------------------------

CREATE FUNCTION audit_digest(
    p_prev bytea, p_seq bigint, p_tenant uuid, p_actor uuid, p_action text, p_entity text,
    p_entity_id text, p_at timestamptz, p_ip inet, p_details jsonb
) RETURNS bytea
    LANGUAGE sql STABLE
    AS $$
        SELECT sha256(
            coalesce(p_prev, '\x'::bytea)
            || convert_to(
                jsonb_build_object(
                    'seq', p_seq,
                    'tenant', p_tenant,
                    'actor', p_actor,
                    'action', p_action,
                    'entity', p_entity,
                    'entity_id', p_entity_id,
                    'at', to_char(p_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
                    'ip', host(p_ip),
                    'details', p_details
                )::text,
                'UTF8'
            )
        )
    $$;

ALTER TABLE audit_log ADD COLUMN seq bigint;

-- Number and hash any entries written before this migration, oldest first.
ALTER TABLE audit_log DISABLE TRIGGER audit_log_append_only;
DO $$
DECLARE
    r          record;
    prev       bytea;
    cur_tenant uuid;
    n          bigint;
BEGIN
    FOR r IN SELECT * FROM audit_log ORDER BY tenant_id, id LOOP
        IF cur_tenant IS DISTINCT FROM r.tenant_id THEN
            cur_tenant := r.tenant_id;
            prev := NULL;
            n := 0;
        END IF;
        n := n + 1;
        UPDATE audit_log
        SET seq = n,
            prev_hash = prev,
            hash = audit_digest(prev, n, r.tenant_id, r.actor_user_id, r.action, r.entity,
                                r.entity_id, r.occurred_at, r.ip, r.details)
        WHERE id = r.id
        RETURNING hash INTO prev;
    END LOOP;
END
$$;
ALTER TABLE audit_log ENABLE TRIGGER audit_log_append_only;

ALTER TABLE audit_log ALTER COLUMN seq SET NOT NULL, ALTER COLUMN hash SET NOT NULL;
CREATE UNIQUE INDEX audit_log_tenant_seq ON audit_log (tenant_id, seq);

CREATE FUNCTION audit_log_chain() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE
    last_seq  bigint;
    last_hash bytea;
BEGIN
    -- One writer per company at a time, so numbers never clash or skip.
    PERFORM pg_advisory_xact_lock(hashtextextended('parttrail.audit.' || NEW.tenant_id::text, 0));
    SELECT seq, hash INTO last_seq, last_hash
    FROM audit_log WHERE tenant_id = NEW.tenant_id ORDER BY seq DESC LIMIT 1;
    NEW.seq := coalesce(last_seq, 0) + 1;
    NEW.prev_hash := last_hash;
    NEW.occurred_at := coalesce(NEW.occurred_at, now());
    NEW.hash := audit_digest(NEW.prev_hash, NEW.seq, NEW.tenant_id, NEW.actor_user_id, NEW.action,
                             NEW.entity, NEW.entity_id, NEW.occurred_at, NEW.ip, NEW.details);
    RETURN NEW;
END
$$;

CREATE TRIGGER audit_log_chain
    BEFORE INSERT ON audit_log
    FOR EACH ROW EXECUTE FUNCTION audit_log_chain();

-- Signed checkpoints of the chain head. The signing key is never in the database, so even
-- someone who rewrites the whole chain cannot produce matching checkpoints.
CREATE TABLE audit_anchors (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id   uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    seq         bigint NOT NULL,
    hash        bytea NOT NULL,
    key_id      text NOT NULL,
    sig_ml_dsa  bytea NOT NULL,
    sig_ed25519 bytea NOT NULL,
    signed_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX audit_anchors_tenant ON audit_anchors (tenant_id, seq);
ALTER TABLE audit_anchors ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON audit_anchors
    USING (tenant_id = current_tenant_id())
    WITH CHECK (tenant_id = current_tenant_id());
CREATE TRIGGER audit_anchors_append_only
    BEFORE UPDATE OR DELETE ON audit_anchors
    FOR EACH ROW EXECUTE FUNCTION forbid_audit_change();
REVOKE ALL ON audit_anchors FROM PUBLIC;
GRANT SELECT, INSERT ON audit_anchors TO parttrail_app;
GRANT EXECUTE ON FUNCTION audit_digest(bytea, bigint, uuid, uuid, text, text, text, timestamptz,
    inet, jsonb) TO parttrail_app;
