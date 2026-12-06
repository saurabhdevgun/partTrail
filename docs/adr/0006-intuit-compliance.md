# 0006: Meeting Intuit's app review

Status: accepted, 2026-12-06

## Context

Every app that connects to a real QuickBooks company must pass Intuit's app assessment
questionnaire before it gets production keys. App Store apps, and any app with more than 500
connected companies, also get a yearly security scan; medium or higher findings must be fixed
within two weeks. Intuit's requirements fall into seven groups: server and transport, common
vulnerabilities, QuickBooks data usage, cookies, OAuth tokens, token-bearing endpoints and user
credentials.

## How PartTrail meets them

| Requirement | Where |
| --- | --- |
| HTTPS only, TLS 1.2+, HSTS | Cloudflare + Fly; `security_headers.py` |
| No caching of sensitive pages | `cache-control: no-store` on every response |
| Unused HTTP methods refused | FastAPI answers 405 to any method a route does not declare |
| No credentials or QuickBooks data in logs | `core/logs.py` masking (ADR 0005) |
| CSRF, including the OAuth flow | `X-CSRF-Token`; single-use, user-bound OAuth `state` |
| XSS | Preact escapes output; no raw HTML from QuickBooks fields |
| SQL injection | Parameterised SQL only; QuickBooks query entity names checked |
| Sessions and access control | Argon2id, TOTP, rotating sessions, roles, row-level security |
| No open redirects | Redirects only to the company's own subdomain |
| Secure, HttpOnly cookies | `__Host-` cookies |
| Tokens never exposed; revoked on disconnect | Server-side only; `connection.disconnect` |
| Refresh token **and realmId** encrypted at rest | Sealed per company (ADR 0004); realmId looked up by an HMAC fingerprint (migration 0006) |
| Encryption key outside the code | Environment / secret manager; KMS at go-live |
| Token-bearing endpoints answer with a redirect | OAuth callback and finish both return 302 |
| Passwords hashed (SHA-256 or better) | Argon2id |
| Keep data only while needed; delete on disconnect | Deleted 30 days after disconnect or loss of access, or at once on the owner's request; daily `purge-disconnected` job |

## The AI features

Intuit forbids giving third parties access to customer data. Sending QuickBooks data to an AI
model provider (Anthropic, OpenAI, Google, xAI) can count as that. Decision:

- AI is **off by default**. The company owner turns it on and agrees to the provider terms.
- The model receives only the rows needed for the one question asked, with names, emails and
  phone numbers masked; never bulk data or the database.
- Only business API plans that do not train on customer data are used, with zero or minimal
  retention where offered.
- The use is disclosed in the questionnaire and in PartTrail's privacy policy.
- Tracing (Arize Phoenix) is self-hosted, so it is not a third party.

Built on Day 13: `ai_settings` (off by default; `enabled` requires a recorded consent),
`app/ai/privacy.py` (names, emails, phones masked; card and SIN numbers removed), traces carry
only masked text passed through the log redactor, and a monthly spending cap applies to
PartTrail's keys.

## API costs

Writes to QuickBooks (Core calls) are free. Reads (CorePlus) are metered: the free Builder tier
allows 500,000 a month, then blocks; a paid tier is needed to list on the QuickBooks App Store.
PartTrail reads QuickBooks only for the one-off import and for changes (CDC), and serves every
screen from its own database, which keeps reads low.

## Still to do before applying

- Privacy policy and end-user licence agreement pages (their URLs are required).
- Intuit's "Connect to QuickBooks" button and a visible disconnect option (frontend, Day 11).
- A scheduled daily run of `python -m app.cli purge-disconnected` (go-live, Day 20).
