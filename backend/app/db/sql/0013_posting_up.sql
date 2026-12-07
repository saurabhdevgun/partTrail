-- Day 16: what's needed to write to QuickBooks, and the state of each document's draft.

-- The chart of accounts (expense categories, bank and card accounts, income, inventory asset).
CREATE TABLE accounts (
    id                   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id            uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    qbo_id               text,
    qbo_sync_token       text,
    qbo_updated_at       timestamptz,
    name                 text NOT NULL,
    fully_qualified_name text,
    account_type         text,
    account_sub_type     text,
    classification       text,
    currency             char(3),
    active               boolean NOT NULL DEFAULT true,
    created_at           timestamptz NOT NULL DEFAULT now(),
    updated_at           timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, qbo_id),
    UNIQUE (tenant_id, id)
);

-- Sales tax codes (in Canada: HST ON, GST, Exempt, Zero-rated...).
CREATE TABLE tax_codes (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id      uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    qbo_id         text,
    qbo_sync_token text,
    qbo_updated_at timestamptz,
    name           text NOT NULL,
    description    text,
    taxable        boolean,
    active         boolean NOT NULL DEFAULT true,
    created_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, qbo_id),
    UNIQUE (tenant_id, id)
);

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['accounts', 'tax_codes'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('CREATE POLICY tenant_isolation ON %I USING (tenant_id = current_tenant_id())'
                       ' WITH CHECK (tenant_id = current_tenant_id())', t);
        EXECUTE format('REVOKE ALL ON %I FROM PUBLIC', t);
        EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON %I TO parttrail_app', t);
        EXECUTE format('CREATE TRIGGER %I BEFORE UPDATE ON %I FOR EACH ROW '
                       'EXECUTE FUNCTION touch_updated_at()', t || '_touch', t);
    END LOOP;
END
$$;

-- A document's draft: what the AI read, as corrected by a person (sealed), and its posting.
-- request_id is sent to QuickBooks with the write and kept, so a retry after a timeout returns
-- the record already made instead of making a second one.
ALTER TABLE documents
    ADD COLUMN draft_kind    text CHECK (draft_kind IN ('expense', 'bill', 'invoice', 'inventory')),
    ADD COLUMN draft_enc     bytea,
    ADD COLUMN post_status   text CHECK (post_status IN ('posting', 'posted', 'failed')),
    ADD COLUMN request_id    uuid,
    ADD COLUMN qbo_type      text CHECK (length(qbo_type) <= 40),
    ADD COLUMN qbo_ids       text[],
    ADD COLUMN posted_at     timestamptz,
    ADD COLUMN posted_by     uuid,
    ADD COLUMN post_error    text CHECK (length(post_error) <= 300),
    ADD CONSTRAINT documents_draft_kind CHECK (draft_enc IS NULL OR draft_kind IS NOT NULL);
