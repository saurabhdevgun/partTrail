# ADR 0003: Customer data stays in Canada

Date: 2026-12-04 · Status: accepted

The first customer runs QuickBooks Online Canada. Neon has no Canadian region, so production uses
PlanetScale Postgres in AWS ca-central-1 (Montreal), which supports pgvector and pg_trgm, with the
app server in Fly.io's Toronto region. Calls to the Claude API are processed outside Canada; the AI
layer will mask personal data (names, emails, phones) before sending (Day 13), and this will be disclosed in the
privacy policy and data-processing agreement.
