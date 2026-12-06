-- Day 8: change sync. A webhook sets change_requested_at; a sync that is already running sees
-- it and goes round once more. last_change_sync_at (row entity = 'changes') is the watermark.
ALTER TABLE sync_state ADD COLUMN change_requested_at timestamptz;
