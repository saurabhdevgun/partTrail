-- Invoices, bills, expenses and new parts typed in by hand, without uploading a file first.
--
-- A typed entry is a document with no file: it goes through the same draft, check and
-- confirm-to-post steps as an upload. Its title (e.g. "Invoice") is sealed like a file name.
ALTER TABLE documents
    ADD COLUMN source text NOT NULL DEFAULT 'upload' CHECK (source IN ('upload', 'typed')),
    ALTER COLUMN file_type DROP NOT NULL,
    ALTER COLUMN size_bytes DROP NOT NULL,
    ALTER COLUMN sha256 DROP NOT NULL,
    ALTER COLUMN content_enc DROP NOT NULL,
    ADD CONSTRAINT documents_file CHECK (
        source = 'typed'
        OR (file_type IS NOT NULL AND size_bytes IS NOT NULL AND sha256 IS NOT NULL
            AND content_enc IS NOT NULL)
    ),
    ADD CONSTRAINT documents_typed_no_file CHECK (
        source = 'upload' OR (content_enc IS NULL AND sha256 IS NULL)
    );
