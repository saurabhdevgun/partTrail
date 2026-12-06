-- The platform database holds no business data: only which companies exist, which database
-- each one uses, what it has switched on, and which QuickBooks company is linked to it (by a
-- keyed fingerprint, never the realmId itself). Everything else is in the company's own database.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'parttrail_platform') THEN
        CREATE ROLE parttrail_platform NOLOGIN;
    END IF;
END
$$;

CREATE TABLE companies (
    id          uuid PRIMARY KEY,                    -- the same id as tenants.id in its database
    slug        text NOT NULL UNIQUE
                CHECK (slug ~ '^[a-z0-9]([a-z0-9-]{1,61}[a-z0-9])$'),
    name        text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 200),
    -- The database and its login share this name.
    db_name     text NOT NULL UNIQUE CHECK (db_name ~ '^ptc_[0-9a-f]{16}$'),
    -- NULL: the main database server. Set when a company is moved to a server of its own.
    db_host     text CHECK (db_host IS NULL OR db_host ~ '^[a-z0-9.-]{1,253}(:[0-9]{1,5})?$'),
    status      text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended')),
    features    text[] NOT NULL DEFAULT '{}',
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);

-- One QuickBooks company can be linked to one PartTrail company only. Webhooks arrive with a
-- realmId and no company, so this is also how they are routed.
CREATE TABLE realm_index (
    realm_hash  bytea PRIMARY KEY CHECK (length(realm_hash) = 32),
    company_id  uuid NOT NULL UNIQUE REFERENCES companies (id) ON DELETE CASCADE,
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- Company logins exist on the same server: they may not even open this database.
DO $$
BEGIN
    EXECUTE format('REVOKE CONNECT, TEMPORARY ON DATABASE %I FROM PUBLIC', current_database());
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO parttrail_platform', current_database());
END
$$;

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO parttrail_platform;
-- The web app reads the directory and records QuickBooks links. Creating, moving and
-- suspending companies is done by operator commands with the admin login.
GRANT SELECT ON companies TO parttrail_platform;
GRANT SELECT, INSERT, DELETE ON realm_index TO parttrail_platform;
