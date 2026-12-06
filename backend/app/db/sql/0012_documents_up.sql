-- Day 15: uploaded documents (receipts, bills, invoices, stock lists).
--
-- The file, its name and everything read from it are sealed with the company key (the same
-- envelope encryption as the QuickBooks tokens): a receipt can carry a card's last digits, an
-- address or a signature. What stays readable is only what the lists and checks need.
CREATE TABLE documents (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id      uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    uploaded_by    uuid NOT NULL,
    status         text NOT NULL DEFAULT 'received'
                   CHECK (status IN ('received', 'reading', 'read', 'failed')),
    file_type      text NOT NULL CHECK (file_type IN ('jpeg', 'png', 'webp', 'tiff', 'pdf', 'xlsx', 'csv')),
    size_bytes     integer NOT NULL CHECK (size_bytes > 0),
    sha256         bytea NOT NULL CHECK (length(sha256) = 32),
    filename_enc   bytea NOT NULL,
    content_enc    bytea NOT NULL,
    -- What was read (text, table rows, hints, the guess and its reasons), sealed.
    extracted_enc  bytea,
    -- The first guess, kept readable for lists: expense, bill, invoice, inventory or unknown.
    guess          text CHECK (guess IN ('expense', 'bill', 'invoice', 'inventory', 'unknown')),
    method         text CHECK (method IN ('text', 'ocr', 'sheet', 'csv')),
    pages          integer CHECK (pages >= 0),
    error          text CHECK (length(error) <= 200),
    created_at     timestamptz NOT NULL DEFAULT now(),
    read_at        timestamptz,
    UNIQUE (tenant_id, sha256),
    FOREIGN KEY (tenant_id, uploaded_by) REFERENCES users (tenant_id, id)
);
CREATE INDEX documents_recent ON documents (tenant_id, created_at DESC);
ALTER TABLE documents ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON documents
    USING (tenant_id = current_tenant_id())
    WITH CHECK (tenant_id = current_tenant_id());
REVOKE ALL ON documents FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON documents TO parttrail_app;
