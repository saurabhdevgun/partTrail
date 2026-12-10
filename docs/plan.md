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

## Found in local testing (2026-12-08)

| # | Problem | Where | Fix | Status |
| --- | --- | --- | --- | --- |
| 1 | Two-step sign-in setup shows no QR code to scan. "Open in my authenticator app" only works on the phone that has the app, so on a computer the owner is stuck. | `frontend/src/screens/SignIn.tsx` (setup step) | Render `otpauth_uri` as a QR code next to the link. Generate it in the browser so the secret never goes to a third party. | Fixed |
| 2 | The manual key is 32 characters in one unbroken string, too hard to type into an app. | `frontend/src/screens/SignIn.tsx`; secret from `backend/app/core/totp.py` | Show it in groups of 4 (`ABCD EFGH …`), add a Copy button, and keep the QR code as the main way. Keep the 160-bit key length. | Fixed |
| 3 | `make migrate` fails on a fresh database: `role "parttrail_platform" does not exist`. The companies list is read before the platform migration creates it. | `backend/app/cli.py:214` | Migrate the platform before reading `directory.companies(...)`. | Fixed |
| 4 | Every API call through the dev server fails with "Open your company's own address." Vite's short proxy form rewrites the Host header, so the company subdomain is lost. | `frontend/vite.config.ts` | `changeOrigin: false` on the `/api` proxy. | Fixed |
| 5 | The Parts list showed QuickBooks service items (Catering, Venue Rental, Hours…), which are things bought or sold, not parts. | `backend/app/search/parts.py`, `frontend/src/screens/Parts.tsx` | Services hidden by default in the list, search bar and dashboard; a "Show services" switch brings them back, labelled "Service". | Fixed |
| 6 | Running the backend DB tests with the dev `.env` loaded wipes the local app's data. The tests drop every company database and reset the platform database at `PARTTRAIL_DATABASE_URL`. | `backend/tests/db/conftest.py` | The tests refuse any database whose name doesn't end in `_test`; `make test` creates and uses `parttrail_test`. | Fixed |
| 7 | No easy way to get realistic truck-parts data into an Intuit sandbox. | `backend/scripts/seed_qbo_sandbox.py` | Script adds suppliers, fleet customers, 22 parts with part numbers, bills and invoices (sandbox only, safe to rerun). | Done |
| 8 | Testing from a phone (nip.io address): connecting QuickBooks ends in "Unknown host." Intuit returns to `localhost:8000`, which the host check refused. | `backend/app/main.py` | In development only, `localhost` is accepted for the QuickBooks callback address (nothing else); it forwards to the company site. | Fixed |
| 9 | Lost the phone with the authenticator app: no way back in. No recovery codes, nobody could reset it, no admin command. | `backend/app/auth/service.py`, `backend/app/api/users.py`, `backend/app/cli.py`, `frontend/src/screens/SignIn.tsx`, `frontend/src/screens/Settings.tsx` | 10 one-time recovery codes shown once at setup (stored hashed; one signs you in and you set up the new phone). Owners and managers reset someone in Settings → Team. `reset-2fa` command for an owner with no codes. Every reset is audited. | Fixed |
