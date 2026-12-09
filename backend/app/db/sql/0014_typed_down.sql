DELETE FROM documents WHERE source = 'typed';
ALTER TABLE documents
    DROP CONSTRAINT documents_typed_no_file,
    DROP CONSTRAINT documents_file,
    ALTER COLUMN file_type SET NOT NULL,
    ALTER COLUMN size_bytes SET NOT NULL,
    ALTER COLUMN sha256 SET NOT NULL,
    ALTER COLUMN content_enc SET NOT NULL,
    DROP COLUMN source;
