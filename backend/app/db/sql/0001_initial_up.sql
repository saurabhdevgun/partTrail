-- PartTrail initial schema.
--
-- Tenant isolation model
--   * Every tenant-owned table has tenant_id and row-level security (RLS).
--   * The app connects as a login role that is a member of parttrail_app. It never owns tables,
--     so RLS always applies to it. The table owner is used only to run migrations.
--   * The current tenant is set per transaction: SELECT set_config('app.tenant_id', '<uuid>', true).
--     No tenant set -> no rows visible and no rows writable (fail closed).
--   * Foreign keys include tenant_id, so a row can never point at another tenant's row.
--   * Lookups that must happen before a tenant is known (subdomain -> tenant, QuickBooks realm
--     -> tenant, sign-up) go through narrow SECURITY DEFINER functions that return ids only.

CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS citext;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'parttrail_app') THEN
        CREATE ROLE parttrail_app NOLOGIN;
    END IF;
    -- Read-only role the AI assistant switches to (SET LOCAL ROLE) before running generated SQL.
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'parttrail_ai_reader') THEN
        CREATE ROLE parttrail_ai_reader NOLOGIN;
    END IF;
END
$$;

CREATE TYPE user_role AS ENUM ('owner', 'manager', 'sales', 'viewer');
CREATE TYPE item_type AS ENUM ('inventory', 'non_inventory', 'service', 'other');
CREATE TYPE sales_doc_type AS ENUM ('invoice', 'sales_receipt', 'credit_memo');
CREATE TYPE purchase_doc_type AS ENUM ('bill', 'expense', 'vendor_credit');
CREATE TYPE payment_type AS ENUM ('customer_payment', 'bill_payment');

-- Current tenant for this transaction, or NULL. A malformed value raises an error (fail closed).
CREATE FUNCTION current_tenant_id() RETURNS uuid
    LANGUAGE sql STABLE
    AS $$ SELECT nullif(current_setting('app.tenant_id', true), '')::uuid $$;

CREATE FUNCTION touch_updated_at() RETURNS trigger
    LANGUAGE plpgsql
    AS $$ BEGIN NEW.updated_at := now(); RETURN NEW; END $$;

-- ---------------------------------------------------------------------------------------------
-- Tenants and users
-- ---------------------------------------------------------------------------------------------

CREATE TABLE tenants (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    slug          text NOT NULL UNIQUE
                  CHECK (slug ~ '^[a-z0-9]([a-z0-9-]{1,61}[a-z0-9])$'),
    name          text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 200),
    country       char(2) NOT NULL DEFAULT 'CA' CHECK (country IN ('CA', 'US')),
    home_currency char(3) NOT NULL DEFAULT 'CAD' CHECK (home_currency IN ('CAD', 'USD')),
    status        text NOT NULL DEFAULT 'active'
                  CHECK (status IN ('active', 'suspended', 'deleted')),
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE users (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    email           citext NOT NULL CHECK (email ~ '^[^@\s]+@[^@\s]+\.[^@\s]+$'),
    full_name       text NOT NULL DEFAULT '',
    role            user_role NOT NULL DEFAULT 'viewer',
    password_hash   text,
    totp_secret_enc bytea,
    is_active       boolean NOT NULL DEFAULT true,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, email),
    UNIQUE (tenant_id, id)
);

-- ---------------------------------------------------------------------------------------------
-- QuickBooks connection and sync bookkeeping
-- ---------------------------------------------------------------------------------------------

CREATE TABLE qbo_connections (
    tenant_id                uuid PRIMARY KEY REFERENCES tenants (id) ON DELETE CASCADE,
    realm_id                 text NOT NULL UNIQUE,
    environment              text NOT NULL CHECK (environment IN ('sandbox', 'production')),
    access_token_enc         bytea,
    refresh_token_enc        bytea,
    access_token_expires_at  timestamptz,
    refresh_token_expires_at timestamptz,
    status                   text NOT NULL DEFAULT 'connected'
                             CHECK (status IN ('connected', 'needs_reauth', 'disconnected')),
    connected_at             timestamptz NOT NULL DEFAULT now(),
    updated_at               timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE sync_state (
    tenant_id           uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    entity              text NOT NULL,
    last_full_import_at timestamptz,
    last_change_sync_at timestamptz,
    last_error          text,
    updated_at          timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, entity)
);

-- ---------------------------------------------------------------------------------------------
-- Master data mirrored from QuickBooks. qbo_id is NULL for records created in PartTrail that
-- have not been pushed yet (Phase 2). QuickBooks ids are unique per entity type and company.
-- ---------------------------------------------------------------------------------------------

CREATE TABLE customers (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id        uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    qbo_id           text,
    qbo_sync_token   text,
    qbo_updated_at   timestamptz,
    display_name     text NOT NULL,
    company_name     text,
    email            citext,
    phone            text,
    billing_city     text,
    billing_region   text,
    balance          numeric(14, 2) NOT NULL DEFAULT 0,
    active           boolean NOT NULL DEFAULT true,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, qbo_id),
    UNIQUE (tenant_id, id)
);
CREATE INDEX customers_name_trgm ON customers USING gin (display_name gin_trgm_ops);

CREATE TABLE vendors (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id      uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    qbo_id         text,
    qbo_sync_token text,
    qbo_updated_at timestamptz,
    display_name   text NOT NULL,
    company_name   text,
    email          citext,
    phone          text,
    balance        numeric(14, 2) NOT NULL DEFAULT 0,
    active         boolean NOT NULL DEFAULT true,
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, qbo_id),
    UNIQUE (tenant_id, id)
);

-- Parts. part_number is the SKU when there is one, else the item name. part_number_norm drops
-- spaces, dashes and case so "abc-12 34", "ABC1234" and "abc 1234" all match.
CREATE TABLE items (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id        uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    qbo_id           text,
    qbo_sync_token   text,
    qbo_updated_at   timestamptz,
    name             text NOT NULL,
    sku              text,
    description      text,
    type             item_type NOT NULL DEFAULT 'inventory',
    unit_price       numeric(14, 4),
    purchase_cost    numeric(14, 4),
    qty_on_hand      numeric(14, 4),
    reorder_point    numeric(14, 4),
    active           boolean NOT NULL DEFAULT true,
    part_number      text GENERATED ALWAYS AS (coalesce(nullif(btrim(sku), ''), name)) STORED,
    part_number_norm text GENERATED ALWAYS AS (
        upper(regexp_replace(coalesce(nullif(btrim(sku), ''), name), '[^A-Za-z0-9]', '', 'g'))
    ) STORED,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, qbo_id),
    UNIQUE (tenant_id, id)
);
CREATE INDEX items_part_norm_trgm ON items USING gin (part_number_norm gin_trgm_ops);
CREATE INDEX items_name_trgm ON items USING gin (name gin_trgm_ops);
CREATE INDEX items_tenant_part_norm ON items (tenant_id, part_number_norm);

-- ---------------------------------------------------------------------------------------------
-- Transactions. Amounts are in the document currency; multiply by exchange_rate for CAD/USD home
-- currency. Sales documents cover invoices, sales receipts (counter sales) and credit memos.
-- ---------------------------------------------------------------------------------------------

CREATE TABLE sales_documents (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id      uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    doc_type       sales_doc_type NOT NULL,
    qbo_id         text,
    qbo_sync_token text,
    qbo_updated_at timestamptz,
    doc_number     text,
    customer_id    uuid,
    txn_date       date NOT NULL,
    due_date       date,
    total          numeric(14, 2) NOT NULL DEFAULT 0,
    tax_total      numeric(14, 2) NOT NULL DEFAULT 0,
    balance        numeric(14, 2) NOT NULL DEFAULT 0,
    currency       char(3) NOT NULL DEFAULT 'CAD',
    exchange_rate  numeric(18, 8) NOT NULL DEFAULT 1 CHECK (exchange_rate > 0),
    memo           text,
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, doc_type, qbo_id),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, customer_id) REFERENCES customers (tenant_id, id)
);
CREATE INDEX sales_docs_date ON sales_documents (tenant_id, txn_date DESC);
CREATE INDEX sales_docs_customer ON sales_documents (tenant_id, customer_id, txn_date DESC);
CREATE INDEX sales_docs_open ON sales_documents (tenant_id, due_date) WHERE balance > 0;

CREATE TABLE sales_lines (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    document_id uuid NOT NULL,
    qbo_line_id text,
    line_num    integer NOT NULL DEFAULT 0,
    item_id     uuid,
    description text,
    qty         numeric(14, 4),
    unit_price  numeric(14, 4),
    amount      numeric(14, 2) NOT NULL DEFAULT 0,
    tax_code    text,
    FOREIGN KEY (tenant_id, document_id) REFERENCES sales_documents (tenant_id, id)
        ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, item_id) REFERENCES items (tenant_id, id)
);
CREATE INDEX sales_lines_doc ON sales_lines (tenant_id, document_id);
CREATE INDEX sales_lines_item ON sales_lines (tenant_id, item_id);

-- Purchase documents: bills (pay later), expenses (QuickBooks "Purchase": cheque, card, cash)
-- and vendor credits.
CREATE TABLE purchase_documents (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id      uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    doc_type       purchase_doc_type NOT NULL,
    qbo_id         text,
    qbo_sync_token text,
    qbo_updated_at timestamptz,
    doc_number     text,
    vendor_id      uuid,
    payee_name     text,
    payment_method text,
    txn_date       date NOT NULL,
    due_date       date,
    total          numeric(14, 2) NOT NULL DEFAULT 0,
    tax_total      numeric(14, 2) NOT NULL DEFAULT 0,
    balance        numeric(14, 2) NOT NULL DEFAULT 0,
    currency       char(3) NOT NULL DEFAULT 'CAD',
    exchange_rate  numeric(18, 8) NOT NULL DEFAULT 1 CHECK (exchange_rate > 0),
    memo           text,
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, doc_type, qbo_id),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, vendor_id) REFERENCES vendors (tenant_id, id)
);
CREATE INDEX purchase_docs_date ON purchase_documents (tenant_id, txn_date DESC);
CREATE INDEX purchase_docs_open ON purchase_documents (tenant_id, due_date) WHERE balance > 0;

CREATE TABLE purchase_lines (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id    uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    document_id  uuid NOT NULL,
    qbo_line_id  text,
    line_num     integer NOT NULL DEFAULT 0,
    item_id      uuid,
    account_name text,
    description  text,
    qty          numeric(14, 4),
    unit_cost    numeric(14, 4),
    amount       numeric(14, 2) NOT NULL DEFAULT 0,
    FOREIGN KEY (tenant_id, document_id) REFERENCES purchase_documents (tenant_id, id)
        ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, item_id) REFERENCES items (tenant_id, id)
);
CREATE INDEX purchase_lines_doc ON purchase_lines (tenant_id, document_id);
CREATE INDEX purchase_lines_item ON purchase_lines (tenant_id, item_id);

-- Money received from customers (customer_payment) or paid to vendors (bill_payment).
CREATE TABLE payments (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id      uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    payment_type   payment_type NOT NULL,
    qbo_id         text,
    qbo_sync_token text,
    qbo_updated_at timestamptz,
    customer_id    uuid,
    vendor_id      uuid,
    txn_date       date NOT NULL,
    total          numeric(14, 2) NOT NULL DEFAULT 0,
    currency       char(3) NOT NULL DEFAULT 'CAD',
    exchange_rate  numeric(18, 8) NOT NULL DEFAULT 1 CHECK (exchange_rate > 0),
    payment_method text,
    memo           text,
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, payment_type, qbo_id),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, customer_id) REFERENCES customers (tenant_id, id),
    FOREIGN KEY (tenant_id, vendor_id) REFERENCES vendors (tenant_id, id),
    CHECK (
        (payment_type = 'customer_payment' AND vendor_id IS NULL)
        OR (payment_type = 'bill_payment' AND customer_id IS NULL)
    )
);
CREATE INDEX payments_date ON payments (tenant_id, txn_date DESC);

-- ---------------------------------------------------------------------------------------------
-- Audit log: append-only. Day 4 adds the hash chain (prev_hash -> hash) for tamper evidence.
-- ---------------------------------------------------------------------------------------------

CREATE TABLE audit_log (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id     uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    actor_user_id uuid,
    action        text NOT NULL,
    entity        text,
    entity_id     text,
    occurred_at   timestamptz NOT NULL DEFAULT now(),
    ip            inet,
    details       jsonb NOT NULL DEFAULT '{}'::jsonb,
    prev_hash     bytea,
    hash          bytea
);
CREATE INDEX audit_log_tenant_time ON audit_log (tenant_id, occurred_at DESC);

CREATE FUNCTION forbid_audit_change() RETURNS trigger
    LANGUAGE plpgsql
    AS $$ BEGIN RAISE EXCEPTION 'audit_log is append-only'; END $$;

CREATE TRIGGER audit_log_append_only
    BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION forbid_audit_change();

-- ---------------------------------------------------------------------------------------------
-- updated_at triggers
-- ---------------------------------------------------------------------------------------------

DO $$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY[
        'users', 'qbo_connections', 'sync_state', 'customers', 'vendors', 'items',
        'sales_documents', 'purchase_documents', 'payments'
    ] LOOP
        EXECUTE format(
            'CREATE TRIGGER %I BEFORE UPDATE ON %I FOR EACH ROW EXECUTE FUNCTION touch_updated_at()',
            t || '_touch_updated_at', t
        );
    END LOOP;
END
$$;

-- ---------------------------------------------------------------------------------------------
-- Row-level security
-- ---------------------------------------------------------------------------------------------

DO $$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY[
        'users', 'qbo_connections', 'sync_state', 'customers', 'vendors', 'items',
        'sales_documents', 'sales_lines', 'purchase_documents', 'purchase_lines', 'payments',
        'audit_log'
    ] LOOP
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

-- The app may read its own tenant row only. Tenants are created through create_tenant().
ALTER TABLE tenants ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_self ON tenants FOR SELECT USING (id = current_tenant_id());

-- ---------------------------------------------------------------------------------------------
-- Narrow lookups that run before a tenant is known. They return ids only.
-- ---------------------------------------------------------------------------------------------

CREATE FUNCTION tenant_id_for_slug(p_slug text) RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = public, pg_temp
    AS $$ SELECT id FROM tenants WHERE slug = lower(p_slug) AND status = 'active' $$;

CREATE FUNCTION tenant_id_for_realm(p_realm_id text) RETURNS uuid
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = public, pg_temp
    AS $$
        SELECT c.tenant_id
        FROM qbo_connections c
        JOIN tenants t ON t.id = c.tenant_id
        WHERE c.realm_id = p_realm_id AND t.status = 'active'
    $$;

CREATE FUNCTION create_tenant(p_slug text, p_name text, p_country char(2) DEFAULT 'CA')
    RETURNS uuid
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = public, pg_temp
    AS $$
DECLARE
    new_id uuid;
BEGIN
    IF lower(p_slug) IN ('www', 'api', 'app', 'admin', 'mail', 'status', 'docs', 'help',
                         'support', 'billing', 'login', 'auth', 'static', 'assets') THEN
        RAISE EXCEPTION 'slug "%" is reserved', p_slug USING ERRCODE = 'check_violation';
    END IF;
    INSERT INTO tenants (slug, name, country, home_currency)
    VALUES (lower(p_slug), btrim(p_name), upper(p_country),
            CASE upper(p_country) WHEN 'US' THEN 'USD' ELSE 'CAD' END)
    RETURNING id INTO new_id;
    RETURN new_id;
END
$$;

-- ---------------------------------------------------------------------------------------------
-- Views. security_invoker makes RLS apply to whoever queries the view.
-- ---------------------------------------------------------------------------------------------

-- Every price a part was sold at, with the list price for comparison (the special-rate history).
CREATE VIEW v_price_history WITH (security_invoker = true) AS
SELECT
    l.tenant_id,
    l.item_id,
    i.part_number,
    i.name                                          AS item_name,
    d.customer_id,
    c.display_name                                  AS customer_name,
    d.doc_type,
    d.doc_number,
    d.id                                            AS document_id,
    d.txn_date,
    l.qty,
    l.unit_price,
    i.unit_price                                    AS list_price,
    round((l.unit_price - i.unit_price) / nullif(i.unit_price, 0) * 100, 2) AS diff_from_list_pct,
    d.currency
FROM sales_lines l
JOIN sales_documents d ON d.tenant_id = l.tenant_id AND d.id = l.document_id
JOIN items i ON i.tenant_id = l.tenant_id AND i.id = l.item_id
LEFT JOIN customers c ON c.tenant_id = d.tenant_id AND c.id = d.customer_id
WHERE d.doc_type IN ('invoice', 'sales_receipt');

-- The most recent price each customer paid for each part.
CREATE VIEW v_last_customer_price WITH (security_invoker = true) AS
SELECT DISTINCT ON (tenant_id, customer_id, item_id)
    tenant_id, customer_id, customer_name, item_id, part_number, item_name,
    unit_price AS last_price, list_price, diff_from_list_pct, txn_date AS last_sold_on,
    doc_number, document_id, currency
FROM v_price_history
WHERE customer_id IS NOT NULL
ORDER BY tenant_id, customer_id, item_id, txn_date DESC, document_id DESC;

-- ---------------------------------------------------------------------------------------------
-- Privileges
-- ---------------------------------------------------------------------------------------------

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC;
REVOKE ALL ON FUNCTION tenant_id_for_slug(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION tenant_id_for_realm(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION create_tenant(text, text, char) FROM PUBLIC;

GRANT USAGE ON SCHEMA public TO parttrail_app, parttrail_ai_reader;
GRANT SELECT ON tenants TO parttrail_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON
    users, qbo_connections, sync_state, customers, vendors, items,
    sales_documents, sales_lines, purchase_documents, purchase_lines, payments
    TO parttrail_app;
GRANT SELECT, INSERT ON audit_log TO parttrail_app;
GRANT SELECT ON v_price_history, v_last_customer_price TO parttrail_app;
GRANT EXECUTE ON FUNCTION tenant_id_for_slug(text), tenant_id_for_realm(text),
    create_tenant(text, text, char) TO parttrail_app;

-- The app may switch to the AI reader role. The AI reader gets its column-level read grants
-- with the assistant on Day 12; until then it can read nothing.
GRANT parttrail_ai_reader TO parttrail_app;
