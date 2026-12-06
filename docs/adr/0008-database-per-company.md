# 0008: Each company in its own database

Date: 2026-12-06. Status: accepted. Replaces the shared-database part of 0002.

## Decision

PartTrail is sold to many companies, and no company's records may sit in a table shared with
another's. Each company gets:

- its own Postgres database, `ptc_<16 hex>`, copied from a migrated template in under a second;
- its own login of the same name, with CONNECT on that database only. PUBLIC's default CONNECT
  is revoked on every company database and on the platform database, so one company's login
  can't open another company's database, or the directory;
- a password derived as HMAC-SHA256(`PARTTRAIL_DB_LOGIN_KEY`, login), so no database password
  is stored anywhere. `python -m app.cli reset-logins` applies a new key.

A small **platform database** is the directory: `companies` (subdomain, name, database, optional
host, status, features) and `realm_index` (QuickBooks realm fingerprint to company, one each way).
No business data is kept there. The web app reads it as `parttrail_platform` and can't create or
change companies; `create-company`, `migrate` and `reset-logins` use the admin login.

Requests: host, then `Directory.by_slug` (cached 30 s), then that company's pool from
`CompanyDatabases`, then `tenant_transaction`. Row-level security stays on inside each database
as a second net, and its tests run in a database holding a stray second company.

## Consequences

- **Connections.** Postgres pools are per database. Each company's pool is small (2 + 4),
  opened on first use and emptied after 10 idle minutes. Past roughly 50 companies active at the
  same time, put PgBouncer (transaction mode) in front.
- **Schema changes.** `python -m app.cli migrate` updates the platform, the template, then every
  company, `early_updates` companies first, and stops at the first failure.
- **Moving a big company.** Copy its database to a server of its own and set `companies.db_host`;
  nothing else changes.
- **Per-company differences** are switches in `companies.features` and settings in the company's
  own database, never separate code.
- **Hosting check before go-live:** the managed Postgres must let the admin login create
  databases and roles (Day 20).
