-- Day 6: importing customers, vendors and parts. The settings page shows, per kind of record,
-- how many were imported, when, and why the last attempt failed (if it did).
ALTER TABLE sync_state
    ADD COLUMN record_count    integer CHECK (record_count >= 0),
    ADD COLUMN last_attempt_at timestamptz;
