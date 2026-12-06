ALTER TABLE qbo_connections
    DROP COLUMN IF EXISTS last_refreshed_at,
    DROP COLUMN IF EXISTS connected_by,
    DROP COLUMN IF EXISTS company_name;
DROP TABLE IF EXISTS oauth_states;
