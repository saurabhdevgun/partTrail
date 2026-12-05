# ADR 0002: Tenant isolation in Postgres

Date: 2026-12-04 · Status: accepted

## Decision

All customer companies share one database. Isolation is enforced by Postgres, not only by app code:

1. Every tenant table has `tenant_id` and a row-level security policy `tenant_id = current_tenant_id()`.
2. The app connects as a login role that is a member of `parttrail_app`. That role is not a superuser,
   cannot bypass RLS and owns no tables. Each transaction runs `SET LOCAL ROLE parttrail_app`.
3. The tenant is set per transaction (`set_config('app.tenant_id', ..., true)`), so a pooled
   connection never carries one tenant into the next request. No tenant set = no rows.
4. Foreign keys include `tenant_id`, so a row can never reference another tenant's row.
5. Views use `security_invoker`, so RLS applies through them.
6. Lookups needed before login (subdomain, QuickBooks realm, sign-up) are `SECURITY DEFINER`
   functions that return ids only.
7. The audit log is insert-only for the app and blocked from UPDATE/DELETE by a trigger for everyone.

## Proof

`backend/tests/db/` checks every tenant table on every CI run: own rows visible, other tenants'
rows invisible and unchangeable, cross-tenant references rejected, and that any new table with a
`tenant_id` column has RLS (the test fails if someone forgets).

## Operations note

Migrations run as the table owner. The runtime login role must never be the owner or a superuser.
