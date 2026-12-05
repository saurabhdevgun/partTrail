# ADR 0001: Technology stack

Date: 2026-12-04 · Status: accepted

## Decision

- Backend: Python 3.12, FastAPI, SQLAlchemy 2, Alembic
- Database: PostgreSQL 16 with row-level security, pg_trgm (part-number search), pgvector (RAG)
- AI: LangGraph orchestration, Claude API (Haiku for routing and SQL, Sonnet for harder questions)
- Frontend: Preact + Vite + Tailwind, under 150 KB of gzipped JavaScript
- Hosting: Cloudflare (DNS, wildcard subdomains, WAF, post-quantum TLS), Fly.io, Neon
- QuickBooks: copy all data once, then sync changes via webhooks + CDC. Reads are metered by Intuit; writes are free.

## Why

Lowest monthly cost for a small number of tenants, one language for API and AI work,
and a database that enforces tenant isolation itself rather than trusting application code.
