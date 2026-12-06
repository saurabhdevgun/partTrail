DROP POLICY IF EXISTS tenant_self_update ON tenants;
REVOKE UPDATE (timezone) ON tenants FROM parttrail_app;
ALTER TABLE tenants DROP COLUMN IF EXISTS timezone;
