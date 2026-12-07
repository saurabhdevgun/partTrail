# What is tested, and how

Every push runs all of this in CI (`.github/workflows/ci.yml`); a red check blocks nothing
by itself, but nothing should be merged or deployed while one is red.

## Security (`backend/tests/db/test_security.py`)

- **Who may call what.** Every endpoint's real requirement, read from its code, must match an
  explicit table. A new endpoint fails the build until someone decides who may use it. Then
  every endpoint is called with no session (must be refused) and as owner, manager, sales and
  viewer (must be allowed or refused exactly as the table says).
- **Hostile input.** SQL injection, script, path tricks, NUL and control characters, emoji,
  20,000-character values, huge and odd numbers, wrong JSON shapes: in every path part, query
  setting and body field of every endpoint (over a thousand calls). Nothing may fail with a
  server error, and no reply may show internals (stack traces, SQL, driver names).
- **Failed sign-ins per network address**: 20 in 10 minutes per company, on top of locking an
  account after 5 wrong passwords. Wrong codes and bad invitation links count too.
- **Rejected input isn't echoed back**: a 422 says which field and why, never what was sent.
- Plus the earlier suites: sign-in, sessions, CSRF, 2FA, tenant isolation, security headers,
  cookie flags, uploads, the AI's SQL checks and masking.
- **Known vulnerabilities**: every Python and npm package is checked against public
  advisories on each run. What ships to browsers must have none; build tools nothing high.

## Speed (`backend/tests/db/test_speed.py`, `frontend/e2e/quality.spec.ts`)

- A busy company: 10,000 customers, 20,000 parts, 40,000 sales with 120,000 lines, 12,000
  bills and expenses, 12,000 payments. Every screen's API calls are timed (middle of five).
  Budget 400 ms each on CI machines; most take 20 to 200 ms. The whole customer list, which
  works out every customer's figures live, has 600 ms (about 350 ms measured); past this size,
  a stored summary refreshed after each sync is the next step.
- Each main screen on a slow phone (weak 4G, processor slowed 4×) must show its heading within
  3.5 seconds; measured about 0.8 s.
- The JavaScript sent to browsers must stay under 150 KB compressed.

## Accessibility (`frontend/e2e/quality.spec.ts`)

- axe-core checks every screen and its key states (answers, open search, a posted draft, the
  sign-in screen) against WCAG 2.2 A and AA, on desktop and phone sizes. Any finding fails.
- Keyboard: Tab reaches everything, focus is always visible and never lands on something
  hidden; the skip link and the search bar work without a mouse.
- 320 px wide (a small phone, or 400% zoom): nothing scrolls sideways.

## How people really use it

- Double-clicks, Enter held down, clicking while it's still working: every action runs once,
  and its button shows a spinner and what it's doing.
- Monkey testing: hundreds of random clicks, keys and hostile text on every screen, seeded so
  any failure can be replayed (`MONKEY_SEED`).
- Limits tested exactly at the edge and one step past it (files, lines, amounts, dates, text).

## The AI

See [evals.md](evals.md).
