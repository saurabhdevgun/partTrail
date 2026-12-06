-- Day 10: "today", "this month" and "due in 7 days" depend on where the shop is. The app checks
-- the name against the IANA list before saving; Postgres would also reject an unknown one.
ALTER TABLE tenants ADD COLUMN timezone text NOT NULL DEFAULT 'America/Toronto'
    CHECK (length(timezone) BETWEEN 1 AND 64);

-- Owners change it from settings: the app role may update this one column of its own company.
GRANT UPDATE (timezone) ON tenants TO parttrail_app;
CREATE POLICY tenant_self_update ON tenants FOR UPDATE
    USING (id = current_tenant_id()) WITH CHECK (id = current_tenant_id());
