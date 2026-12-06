# ADR 0005: Server logs with personal data masked

Date: 2026-12-05 · Status: accepted

## Decision

- One JSON object per line on stdout (Fly.io collects it). Fields: time, level, event,
  request_id, tenant (subdomain), user (id), plus event fields.
- One `http.request` line per request (method, path, status, duration). Query strings and
  bodies are never logged: they carry one-time codes, passwords and customer data.
- Every audited action also writes an `audit.<action>` log line; QuickBooks and Intuit calls
  write `quickbooks.call` / `intuit.oauth` lines (path, status, attempt, duration, intuit_tid).
- Crashes write `http.error` with a masked stack trace; the user sees a plain message and the
  request id to quote to support.
- Uvicorn's own access log is off (`--no-access-log`) because it prints query strings.

## Masking (app/core/logs.py), applied to every record from every library

| Data | Logged as |
| --- | --- |
| Card numbers (Luhn-valid 13–19 digits) | `[card ****1234]` |
| SIN / SSN | `[gov-id]` |
| Phone numbers, addresses | `[phone]`, `[address]` |
| Passwords, tokens, keys, cookies, codes, secrets (by field name), Bearer/Basic credentials, long random strings | `[secret]` / `[token]` |
| Emails, people's and companies' names | keyed pseudonym, e.g. `email:3f9a1c0b2e` |
| IP addresses | shortened to /24 (IPv4) or /48 (IPv6) |

## Why masking rather than encryption

Logs must stay searchable, and log storage should never hold keys. Pseudonyms (HMAC-SHA256 with a
key derived from the root key) let support follow one person through the logs without being able
to read their email. The full record of who did what, with real values, is the encrypted,
tamper-evident audit log in the database.
