# 0007: How the data assistant answers questions safely

Date: 2026-12-06. Status: accepted.

## Decision

The assistant answers with SQL over our own Postgres copy of the QuickBooks data, not with
embeddings (RAG): the questions are about amounts, dates and counts, which SQL gets exactly right.

0. **Filter** (`app/ai/question_filter.py`, added Day 14b). Before any AI call, the question
   is embedded on our own server (all-MiniLM-L6-v2 via ONNX Runtime, pinned and checksummed)
   and compared in pgvector with example questions. It is stopped with a fixed reply when it
   is clearly nearest a blocked example (off topic, rule-breaking, a change request, small
   talk), or when it is far from every allowed example outside a conversation. Measured on 250+
   held-out questions (tests/db/test_eval_question_filter.py, gated in CI): 1.5% of real
   questions wrongly stopped; 63% of off-topic, 68% of rule-breaking and all small talk stopped
   at no AI cost. Change requests mostly pass (5%): a topic model can't tell "send Maple
   Freight a reminder" from "show Maple Freight's invoices"; the router refuses them.
   English only: questions in other languages are likely to be stopped as off topic.
1. **Route.** One model call returns JSON: `data` (with SQL), `help`, `action`, `not_allowed`
   or `off_topic`. Only `data` goes further. `action`, `not_allowed` and `off_topic` get fixed
   replies, so the assistant can't be steered into general chat or into promising changes.
2. **Check** (`app/ai/sqlguard.py`). One SELECT/WITH; approved functions only (this is what
   blocks `set_config()`, which could otherwise switch the company); no other schemas, system
   catalogues, comments, `$` or prefixed strings; only the views the person's role allows
   (`app/ai/datasets.py`). Rows capped at 200.
3. **Run** as `parttrail_ai_reader`: read-only transaction, `search_path = ai`, 5 second limit.
   The `ai` views are `security_invoker`, so row-level security applies, and the role has
   column grants only: no emails, phone numbers, memos, QuickBooks ids or sealed data.
4. **Answer.** A second call phrases the rows (first 50) as a short answer; the full table is
   returned too, with the SQL, so people can check the working.

A refused or failed query gets one retry with the reason. Names, emails and phone numbers are
masked in both calls; the model writes `'[CUSTOMER_1]'` in SQL and the real name goes back in,
quotes doubled, before the check.

## Why not only the database layers?

Row-level security reads the company from a setting the session can change. The reader role
can't be stopped from calling `set_config()` without superuser changes to `pg_catalog`, so the
checker's function list is the guard for that, tested in `tests/unit/test_sqlguard.py`. Per-role
view limits are also enforced by the checker; the database role is shared by all roles.
