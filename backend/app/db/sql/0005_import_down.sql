ALTER TABLE sync_state
    DROP COLUMN IF EXISTS last_attempt_at,
    DROP COLUMN IF EXISTS record_count;
