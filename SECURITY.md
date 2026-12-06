# Security

PartTrail holds its customers' financial data, so security rules apply from the first commit.

## Rules for this codebase

1. No secrets in git. Use environment variables; `.env` is ignored and CI scans for leaked keys.
2. Every tenant's data is isolated twice: in API permission checks and in Postgres row-level security.
3. Sensitive fields are encrypted at rest with a per-company AES-256 key, wrapped by ML-KEM-1024
   inside a root/KMS key (see `docs/adr/0004-encryption.md`).
4. All traffic uses TLS 1.3 with hybrid post-quantum key agreement (X25519 + ML-KEM) at the edge.
5. Every response carries security headers (see `backend/app/core/security_headers.py`).
6. The AI assistant only runs read-only, validated SQL limited to the user's tenant and role.
7. Production refuses to start with unsafe settings (see `backend/app/core/config.py`).
9. Server logs mask cards, government IDs, phones, secrets and addresses, and pseudonymise
   emails and names before writing (see `docs/adr/0005-logging.md`).
8. The audit log is a per-company hash chain with ML-DSA-65 + Ed25519 signed checkpoints;
   `python -m app.cli verify-audit --slug <company>` checks it.

## Reporting a problem

Email the maintainers privately. Do not open a public issue for security problems.
