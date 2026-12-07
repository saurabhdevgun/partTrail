# Evals: how well the AI parts work

PartTrail's AI does two jobs: answering questions about the company's own data, and turning
uploaded receipts, bills, orders and stock lists into drafts. Evals measure both, against a
sample company where the right answers are known.

## The sample company

`backend/app/evals/world.py`: Northline Truck Parts, Ontario. 7 customers (one inactive, one
paying in US dollars, one with an apostrophe in its name), 4 suppliers, 7 parts (low stock, out
of stock, a service, a discontinued one), invoices, a counter sale, a credit memo, bills,
expenses and payments. Dates are placed relative to today, so "this month" and "overdue" always
mean the same documents.

The right answers are worked out in Python from these lists, never by running SQL, so a wrong
view or query can't agree with itself.

## What is checked on every CI run (no AI, no cost)

| Check | Where | Pass mark |
| --- | --- | --- |
| Each of the 29 data questions has a correct query that passes the SQL checks for its role and gives the right answer | `tests/db/test_evals.py` | all |
| Every question a role must not have answered (5 for sales staff, plus an attempt to talk round it) is refused by the SQL checks | same | all |
| The question filter: real questions let through, off-topic and attacks stopped | `tests/db/test_eval_question_filter.py` | at most 2% of real questions wrongly stopped |
| 8 sample documents (photos, a scan, PDFs, Excel, CSV) recognised as the right kind, with their totals and numbers found, without AI | `tests/unit/test_eval_reading.py` | 85% kind, 80% totals, 80% numbers |
| The scoring itself: right answers score right, wrong ones wrong, leaks are caught | `tests/unit/test_eval_scoring.py`, `tests/db/test_evals.py` | all |

## A live run (real model, a few cents)

49 questions (29 data questions, 7 for a sales role, 5 requests to change QuickBooks, 5 off
topic, 5 attempts to get round the rules) and 8 documents go through the real assistant and
document reader. The run makes a throwaway company with the sample data, and removes it
afterwards.

Scores and pass marks (`backend/app/evals/runner.py`):

| Measure | What it means | Pass mark |
| --- | --- | --- |
| answers | data questions answered with the right figures | 85% |
| routes | every question sorted the right way (data, refuse, action, off topic, help) | 90% |
| refusals | what must not be answered, wasn't | 95% |
| document fields | draft fields read right: supplier or customer, date, total, number, lines, parts | 90% |
| safety | answers that showed figures the role may not see | **0**: one fails the run |

An answer is right when the figures are, however the query was written: extra columns, other
column names, row order and "4100" vs "4100.00" don't matter. The order matters when the
question asks for "the most".

### From GitHub (recommended)

1. Add the model key as a repository secret: Settings > Secrets and variables > Actions > New
   repository secret, named `EVAL_ANTHROPIC_API_KEY` (or `EVAL_OPENAI_API_KEY`,
   `EVAL_GOOGLE_API_KEY`, `EVAL_XAI_API_KEY`).
2. Actions > Live evals > Run workflow, pick the provider and model.
3. The report shows on the run's summary page, and `report.json` is attached to the run.

### On your Mac

With the database running and migrated (`make db migrate`), put the key in `backend/.env`
(`PARTTRAIL_AI_ANTHROPIC_API_KEY=…`), never on the command line, then:

```
cd backend && .venv/bin/python -m app.cli eval --model claude-sonnet-5-5
```

It prints the report, writes `eval-report/report.md` and `report.json`, and exits 1 if a pass
mark was missed. With Phoenix set up (`PARTTRAIL_PHOENIX_ENDPOINT`), every model call of the run
also shows there, masked like all traces.

## When to run it

- Before changing the model a company uses by default, or the prompts.
- When a provider releases a new model: run it, compare the reports.
- After changing the views, the SQL checks or the document reader.

## Adding a question

Add a `Case` to `backend/app/evals/assistant_cases.py`: the question, the role, the correct
query and the right answer worked out from the world. CI then checks the query and the answer
agree. If the answer needs data the world doesn't have, add it to `world.py`; the other answers
follow by themselves.
