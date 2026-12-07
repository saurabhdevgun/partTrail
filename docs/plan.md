# MVP plan

The full plan lives in the shared doc "PartTrail — MVP Build Plan". Progress by day:

| Day | Work | Status |
| --- | --- | --- |
| 1 | Repo, project layout, CI, linting, test setup, local Postgres | Done |
| 2 | Database schema and row-level security | Done |
| 3 | Sign-up, login, 2FA, roles, tenant from subdomain | Done |
| 4 | Encryption and audit log | Done |
| 5 | QuickBooks connect (OAuth) | Done |
| 6 | Server logging with masking; import customers, vendors and parts | Done |
| 7 | Import transactions (invoices, receipts, bills, expenses, payments) | Done |
| 8 | Ongoing sync (webhooks + change data capture) | Done |
| 9 | Search API: parts, customers, invoices by customer and part | Done |
| 10 | Money API: daily in/out, expenses, bills due, revenue | Done |
| 11 | Frontend shell (from the approved v2 wireframes) | Done |
| 12 | Dashboard, Parts, Part and Settings screens | Done |
| 13 | AI model layer (Claude, OpenAI, Gemini, Grok) + Phoenix tracing | Done |
| 14 | Semantic router + guarded SQL assistant | Done |
| 14b | Database per company; question filter (MiniLM + pgvector) with evaluation | Done |
| 15 | Document intake: filename, OCR (no AI yet) | Done |
| 16 | AI extraction + confirmed QuickBooks writes | Done |
| 17 | Chat, upload and review screens | Done |
| 18 | Evals | Done |
| 19 | UI, accessibility, speed and security tests | Done |
| 20 | Go live | Ready: your setup steps in docs/go-live.md |
