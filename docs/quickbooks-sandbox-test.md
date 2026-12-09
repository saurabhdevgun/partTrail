# Connect your Intuit sandbox (about 15 minutes, on your Mac)

This proves the real Intuit sign-in works end to end. Run it in your Mac's own Terminal
(not through Claude): it needs to install packages and open a browser.

## You need

- Python 3.12+ (`python3 --version`), Node 22+, Docker Desktop (for Postgres)
- Your Intuit app's **Development** keys and a **sandbox company** (Intuit developer portal)
- In the Intuit app, under Development → Redirect URIs:
  `http://localhost:8000/api/integrations/quickbooks/callback`

## Steps

```bash
cd ~/sanabhTech/parttrail
git pull origin main
cp .env.example .env
```

Edit `.env` and set:

```
PARTTRAIL_PUBLIC_PORT=8000
PARTTRAIL_QBO_CLIENT_ID=<Development Client ID>
PARTTRAIL_QBO_CLIENT_SECRET=<Development Client Secret>
PARTTRAIL_QBO_ENVIRONMENT=sandbox
PARTTRAIL_QBO_REDIRECT_URI=http://localhost:8000/api/integrations/quickbooks/callback
```

Then:

```bash
set -a; source .env; set +a      # load the settings into this Terminal
make setup && make db && make migrate
cd backend
.venv/bin/python -m app.cli create-company --slug demo --name "Demo Parts" --owner-email you@example.com
```

Copy the token from the printed link (the part after `#token=`) and set your password:

```bash
curl -s http://demo.localhost:8000/api/auth/accept-invite -H 'Content-Type: application/json' \
  -d '{"token":"<TOKEN>","full_name":"Your Name","password":"<a long password>"}'
```

(Start the API first in a second Terminal: `set -a; source .env; set +a; make api`.)

Now connect QuickBooks:

```bash
.venv/bin/python scripts/qbo_sandbox_check.py --site http://demo.localhost:8000 --email you@example.com
```

The script signs you in, helps you turn on 2FA, prints the Intuit link, and asks for the
address your browser ends on. Success looks like:

```
Result: http://demo.localhost:8000/settings/quickbooks?connected=1
Status: connected | Sandbox Company_US_1
```

## Fill the sandbox with truck-parts test data

Intuit's sample company sells party supplies. To test with trucking parts instead, once the
company is connected (in Settings or with the script above):

```bash
cd backend
.venv/bin/python scripts/seed_qbo_sandbox.py --slug demo --dry-run   # what it would add
.venv/bin/python scripts/seed_qbo_sandbox.py --slug demo             # add it
.venv/bin/python -m app.cli sync-changes --slug demo                 # bring it into PartTrail
```

It adds 4 suppliers, 5 fleet customers, 22 inventory parts with part numbers (BC-3030,
SL-221, FF-5320, AL-160…; some running low), 9 bills (some due this week, some overdue) and
18 invoices at differing customer prices (with HST ON for a Canadian sandbox). It only runs against a sandbox connection and is
safe to run again: anything already there is left alone. All names are invented.

## If something goes wrong

| Message | Fix |
| --- | --- |
| `QuickBooks isn't set up on this server yet` | `.env` not loaded: run `set -a; source .env; set +a` |
| Intuit says the redirect URI is invalid | It must match the Intuit app exactly, including `http` and port `8000` |
| `error=expired` | The link is single-use and lasts 10 minutes: run the script again |
| `error=other_account` | That sandbox company is already linked to another PartTrail company |
