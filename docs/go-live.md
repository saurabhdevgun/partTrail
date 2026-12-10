# Going live: DigitalOcean, Toronto

Everything runs in DigitalOcean's Toronto region: the app, its scheduled jobs and the
database. Company data never leaves Canada, except text sent to an AI provider when a company
owner turns the assistant on (see the privacy policy).

Keys, passwords and tokens go only into your password manager, your Mac's terminal, and the
DigitalOcean and GitHub settings pages. Never into chat, email or the repository.

## What runs where

| Piece | What it is | Defined in |
| --- | --- | --- |
| `web` | The API and the web app, 2 worker processes on a 1 GB instance | `.do/app.yaml` |
| `migrate` | Before every release: update the directory, the template and every company database | `.do/app.yaml` |
| `sync-changes` | Every 15 minutes: what changed in QuickBooks, for every company | `.do/app.yaml` |
| `nightly` | 3:15 am Toronto time: purge data 30 days after a disconnect, sign the audit logs | `.do/app.yaml` |
| `parttrail-db` | Managed PostgreSQL 16: the directory, the template, one database per company | DigitalOcean panel |

Releases go out only after every CI check passes on `main` (`.github/workflows/deploy.yml`).

## One-time setup

### 1. Accounts and the domain

1. Make a DigitalOcean account (Teams), turn on two-step sign-in, and set a billing alert.
2. Buy the domain (the files assume `parttrail.app`; to use another, change it in
   `.do/app.yaml` and `PARTTRAIL_BASE_DOMAIN`). Point its name servers to DigitalOcean
   (`ns1.digitalocean.com`, `ns2…`, `ns3…`) and add it under Networking > Domains. Company
   subdomains need a wildcard certificate, which App Platform issues for domains on
   DigitalOcean DNS.

### 2. The database

1. Databases > Create > PostgreSQL 16, region **Toronto (TOR1)**, name `parttrail-db`. Start
   with a small production plan; add a standby node when there are paying customers.
2. In the cluster, Users & Databases > add a database named `parttrail` (the directory).
3. Trusted sources: for now add only your Mac's current address (you run steps 3 and 4 from
   it). The app is added in step 5, and your Mac removed in step 6.
4. From the cluster's Overview, copy the `doadmin` connection string. In it, change
   `postgresql://` to `postgresql+psycopg://` and the database to `parttrail`, and keep
   `sslmode=require`.

### 3. Keys (on your Mac)

```
cd backend
.venv/bin/python -m app.cli generate-secrets
```

Save all five lines in your password manager. `PARTTRAIL_DATA_KEY`, `PARTTRAIL_KEM_SEED` and
`PARTTRAIL_AUDIT_SIGNING_SEED` can never be replaced without re-encrypting every company: keep
a second copy somewhere safe and offline.

### 4. Prepare the database (on your Mac)

In one terminal session (the values stay in that session only):

```
cd backend
export PARTTRAIL_ENVIRONMENT=production PARTTRAIL_BASE_DOMAIN=parttrail.app \
       PARTTRAIL_CLIENT_IP_HEADER=do-connecting-ip PARTTRAIL_EMBEDDING_MODEL_DIR=.models/minilm
export PARTTRAIL_ADMIN_DATABASE_URL='<the doadmin URL from step 2.4>'
export PARTTRAIL_DATABASE_URL="$PARTTRAIL_ADMIN_DATABASE_URL"   # for these steps only
# …and the five keys from step 3, plus PARTTRAIL_QBO_CLIENT_ID / _SECRET (step 7):
export PARTTRAIL_DATA_KEY=… PARTTRAIL_KEM_SEED=… PARTTRAIL_AUDIT_SIGNING_SEED=… \
       PARTTRAIL_DB_LOGIN_KEY=… PARTTRAIL_QBO_CLIENT_ID=… PARTTRAIL_QBO_CLIENT_SECRET=…

.venv/bin/python -m app.cli download-model --to .models/minilm   # if not done (make models)
.venv/bin/python -m app.cli migrate                   # directory, template, roles
.venv/bin/python -m app.cli load-question-examples    # the question filter's examples
.venv/bin/python -m app.cli check-database            # every line should start with ✓
.venv/bin/python -m app.cli platform-login            # prints the web app's database URL
```

`check-database` creates a throwaway company on the real server, checks that its login opens
its own database and nothing else, then removes it. If any line shows ✗, stop and fix it
first. `platform-login` prints a secret: paste it straight into step 5's
`PARTTRAIL_DATABASE_URL`, nowhere else.

### 5. The app

1. Apps > Create App > connect GitHub (`saurabhdevgun/partTrail`), then import the spec
   `.do/app.yaml` (or `doctl apps create --spec .do/app.yaml`).
2. Settings > Environment variables, fill every value marked secret:
   - `PARTTRAIL_DATABASE_URL`: the output of `platform-login`
   - the five keys from step 3
   - `PARTTRAIL_QBO_CLIENT_ID`, `PARTTRAIL_QBO_CLIENT_SECRET`, `PARTTRAIL_QBO_WEBHOOK_VERIFIER`
     (step 7)
   - on the `migrate` job only: `PARTTRAIL_ADMIN_DATABASE_URL` (the doadmin URL)
   - PartTrail's own AI keys, only if you offer them to companies; leave the others empty.
3. In the database's Trusted sources, add the app `parttrail`.
4. Deploy. Watch the `migrate` step, then open `https://parttrail.app/api/health`.

### 6. Close the door behind you

Remove your Mac's address from the database's trusted sources. Close the terminal from step 4.

### 7. Intuit production keys

In the Intuit Developer portal, for the production app:

| Field | Value |
| --- | --- |
| Redirect URI | `https://parttrail.app/api/integrations/quickbooks/callback` |
| Host domain | `parttrail.app` |
| Launch URL | `https://parttrail.app` |
| Disconnect URL | `https://parttrail.app` |
| Privacy policy | `https://parttrail.app/privacy.html` |
| End-user licence (terms) | `https://parttrail.app/terms.html` |
| Webhook endpoint | `https://parttrail.app/api/integrations/quickbooks/webhooks` (Account, Bill, BillPayment, CreditMemo, Customer, Invoice, Item, Payment, Purchase, SalesReceipt, Vendor, VendorCredit) |

Intuit asks you to complete its app assessment before issuing production keys; the privacy
policy and terms must be final by then. Put the keys and the webhook verifier token into the
app's settings (step 5.2), never anywhere else.

### 8. Releases from GitHub

1. DigitalOcean > API > Generate token, limited to this app if offered; GitHub > repository
   Settings > Secrets > Actions: `DIGITALOCEAN_ACCESS_TOKEN`, and `DIGITALOCEAN_APP_ID` (from
   `doctl apps list`).
2. Settings > Secrets and variables > Actions > Variables: `DEPLOY_ENABLED` = `true`. Until
   then, nothing deploys.
3. Optional: Settings > Environments > `production` > required reviewers, to approve each
   release by hand.

### 9. The first company

```
.venv/bin/python -m app.cli create-company --slug acme-trucks --name "Acme Truck Parts" --owner-email owner@acme.example
```

(Run it like step 4, from a terminal with the same variables and your Mac temporarily trusted
again; or from the `web` component's Console in DigitalOcean with `PARTTRAIL_ADMIN_DATABASE_URL`
set for that one command.) It prints the owner's invitation link: send it to them. They choose
a password, set up two-step sign-in, connect QuickBooks and import.

## Before telling anyone it's live

- [ ] `check-database` all ✓, and the first release's `migrate` step green
- [ ] `https://parttrail.app/api/health` answers `ok`; `https://acme-trucks.parttrail.app`
      shows the sign-in page with a valid certificate
- [ ] privacy policy and terms final (lawyer-reviewed), draft notices removed
- [ ] Intuit production keys in; a real QuickBooks company connected, imported, disconnected
      and reconnected once
- [ ] a webhook arrives (change a customer in QuickBooks; it shows within a minute)
- [ ] the `sync-changes` and `nightly` jobs have each run once without errors
- [ ] Monitoring > Uptime: a check on `https://parttrail.app/api/health`, alerting your email
- [ ] backups: the cluster's daily backups and point-in-time restore are on; restore one into a
      new cluster once, to know it works (repeat every few months)
- [ ] keys from step 3 stored twice, one copy offline

## Good to know

- **Failed sign-in limit**: counted per worker process, so with 2 workers an address gets up
  to about twice the limit before being stopped. Fine for now; a shared store is the step
  if the app grows to many instances.
- **AI tracing (Phoenix)** is off in production unless `PARTTRAIL_PHOENIX_ENDPOINT` is set.
- **Live evals** against the real model: the "Live evals" workflow (docs/evals.md).
- **Rotating a company's key**: `python -m app.cli rotate-key --slug …`.
- **Checking an audit log**: `python -m app.cli verify-audit --slug …`.
- **Someone lost the phone with their authenticator app**: they type one of their 10
  recovery codes (shown once when they turned on 2-step sign-in) at the code step. Without
  codes, an owner or manager resets them in Settings → Team. An owner with nobody to do that
  asks you: confirm it's really them (call the number you have on file; an email alone isn't
  enough), then `python -m app.cli reset-2fa --slug … --email …`. They're signed out
  everywhere and set up a new app at their next sign-in. Each reset is in the audit log.
