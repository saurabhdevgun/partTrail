# ADR 0004: Post-quantum encryption at rest and signed audit checkpoints

Date: 2026-12-04 · Status: accepted

## Decision

Envelope encryption with no RSA or elliptic-curve step anywhere in the chain:

```
root key (AES-256-GCM; cloud KMS key in production)
  └─ wraps ─ ML-KEM-1024 layer (FIPS 203): HKDF-SHA256 key from the KEM shared secret, AES-256-GCM
       └─ wraps ─ company data key (AES-256, versioned, one row per version in tenant_keys)
            └─ seals ─ secrets (2FA seeds; QuickBooks tokens from Day 5)
```

- A company key opens only with both the root key and the ML-KEM private key.
- Every sealed value is bound to its company and field (AES-GCM associated data), so a value
  copied into another row or company fails to open.
- Rotation (`python -m app.cli rotate-key --slug X`) adds a key version and re-seals every
  registered sealed column (`app/security.py: SEALED_COLUMNS`). Older versions stay readable.
- Values sealed before Day 4 (format 1) still open and are moved to the company key on next use.
- Data in transit: TLS 1.3 with hybrid X25519 + ML-KEM key agreement, terminated at Cloudflare.

Audit log:

- Each company's entries are numbered 1, 2, 3… inside the database (per-company advisory lock),
  and each entry's SHA-256 hash covers its content and the previous hash.
- `anchor-audit` signs the chain head with ML-DSA-65 (FIPS 204) **and** Ed25519; both must verify.
  The signing key is never stored in the database, so a full rewrite of the chain by someone with
  database access is caught at the next `verify-audit`.

## Secrets

`python -m app.cli generate-secrets` prints `PARTTRAIL_DATA_KEY`, `PARTTRAIL_KEM_SEED` and
`PARTTRAIL_AUDIT_SIGNING_SEED`. Production refuses to start with the development defaults.
Losing the data key or KEM seed makes encrypted values unreadable: keep an offline backup.

## Still to do

- Day 15: replace `LocalRootKey` with the cloud KMS adapter (AWS KMS ca-central-1).
- Day 7: schedule `anchor-audit` hourly in the background worker.

## Update 2026-12-05: ML-KEM-1024

New company keys are wrapped with ML-KEM-1024 (wrap format 2), the strongest FIPS 203 parameter
set. Keys wrapped with ML-KEM-768 (format 1) still open; `rotate-key` moves a company to format 2.
HQC (NIST's backup KEM) and SLH-DSA were tested and work via liboqs (see `experiments/`), but HQC's
standard is not final (expected 2027) and liboqs is for research, so they are not used yet. The
format byte lets HQC be added as a second layer later without changing stored data.
