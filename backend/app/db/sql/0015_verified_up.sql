-- After a write to QuickBooks: was it read back and found as sent, and kept in our tables?
-- verify_digest is a hash of the facts sent (who, which lines, amounts): no names or numbers.
ALTER TABLE documents
    ADD COLUMN verify_digest text CHECK (verify_digest ~ '^[0-9a-f]{64}$'),
    ADD COLUMN verified_at   timestamptz,
    ADD COLUMN verify_note   text CHECK (length(verify_note) <= 300);
-- Posts made before this existed have no digest and stay as they were (not marked checked).
CREATE INDEX documents_unverified ON documents (posted_at)
    WHERE post_status = 'posted' AND verified_at IS NULL;
