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
make db         # start Postgres
make migrate    # create the tables
make api        # API on http://localhost:8000
make web        # web app on http://localhost:5173
make test       # unit + API tests
make e2e        # UI tests in a real browser (desktop + phone size)
```

## Status

MVP build in progress. See `docs/plan.md` for the day-by-day plan.
