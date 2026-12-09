# PartTrail

Parts, prices and money for heavy-truck parts suppliers, built on top of QuickBooks Online.

- Search any part number and see stock, cost and every invoice it appeared on
- See the special price you gave each customer for each part
- Daily money in, money out, expenses and bills due
- Ask questions in plain English ("How many 4321-B do I have left?")
- Each customer company gets its own address: `<company>.parttrail.app`

## Layout

| Folder | What it is |
| --- | --- |
| `backend/` | FastAPI API, Postgres models, QuickBooks sync, AI assistant |
| `frontend/` | Preact + Vite web app (desktop and mobile) |
| `docs/` | Architecture, security and decision records |
| `.github/workflows/` | CI: lint, type checks, unit, API and UI tests on every push |

## Run it locally

Needs Python 3.12+, Node 22+ and Docker.

```bash
cp .env.example .env
make setup      # install dependencies
make db         # start Postgres (with pgvector)
make models     # the question filter's local model, once (about 90 MB)
make migrate    # platform database, company template, every company
make api        # API on http://localhost:8000
make web        # web app on http://localhost:5173
make test       # unit + API tests (in their own parttrail_test database)
make e2e        # UI tests in a real browser (desktop + phone size)
```

## Create a company

Companies are created by the operator for now (self-serve sign-up comes later):

```bash
cd backend
.venv/bin/python -m app.cli create-company --slug acme-trucks --name "Acme Trucks" \
    --country CA --owner-email owner@acmetrucks.ca
```

Each company gets its own Postgres database and its own database login, which can open that
database and nothing else (see `docs/adr/0008-database-per-company.md`). It prints a one-time link (valid 7 days) for the owner to set a password. Owners must
turn on two-step sign-in (an authenticator app) before they can use the app.

For local development set `PARTTRAIL_BASE_DOMAIN=localhost` and `PARTTRAIL_PUBLIC_PORT=5173`,
then open `http://acme-trucks.localhost:5173`. To try it from your phone on the same Wi-Fi, see
[docs/phone-testing.md](docs/phone-testing.md).

Upgrading from before Day 14b? Development databases made before each company had its own
database won't migrate: run `docker compose down -v` (deletes local data), then `make db`,
`make migrate` and `create-company` again.

## Going live

Production runs on DigitalOcean in Toronto (app, jobs and database, all in Canada): the
one-time setup, Intuit settings and the go-live checklist are in [docs/go-live.md](docs/go-live.md).

## What is tested

Security, speed, accessibility and real-world use, on every push: see
[docs/quality.md](docs/quality.md).

## Evals

How well the assistant and the document reader work is measured against a sample company with
known answers: every CI run checks the questions, refusals and document reading without AI, and
a live run scores a real model. See [docs/evals.md](docs/evals.md).

## Status

MVP build in progress. See `docs/plan.md` for the day-by-day plan.

Working now: sign-in with 2-step codes, the QuickBooks connection, import and ongoing sync,
search, the Home dashboard, Customers (invoices filtered by part number), Parts ("What did I
charge…"), and Settings (QuickBooks, time zone, team invitations).

To try it: after `make migrate`, create a company with the `create-company` command above, open the
invitation link it prints (replace the host with `acme-trucks.localhost:5173`), set a password,
connect the QuickBooks sandbox in Settings, then press "Import from QuickBooks".
