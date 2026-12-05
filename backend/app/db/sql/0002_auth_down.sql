DROP TABLE IF EXISTS invites;
DROP TABLE IF EXISTS sessions;
DROP TYPE IF EXISTS mfa_state;
ALTER TABLE users
    DROP COLUMN IF EXISTS last_login_at,
    DROP COLUMN IF EXISTS locked_until,
    DROP COLUMN IF EXISTS failed_login_count,
    DROP COLUMN IF EXISTS totp_last_step,
    DROP COLUMN IF EXISTS totp_enabled;
