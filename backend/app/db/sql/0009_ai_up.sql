-- Day 13: the AI model layer.

-- One row per company. AI is OFF until the owner turns it on and accepts that questions (with
-- names, emails and phone numbers masked) are sent to the chosen model provider. See ADR 0006.
CREATE TABLE ai_settings (
    tenant_id         uuid PRIMARY KEY REFERENCES tenants (id) ON DELETE CASCADE,
    enabled           boolean NOT NULL DEFAULT false,
    provider          text NOT NULL DEFAULT 'anthropic'
                      CHECK (provider IN ('anthropic', 'openai', 'google', 'xai')),
    model             text NOT NULL CHECK (length(model) BETWEEN 1 AND 100),
    -- 'platform': PartTrail's key, billed by PartTrail. 'own': the company's key, billed to them.
    key_source        text NOT NULL DEFAULT 'platform' CHECK (key_source IN ('platform', 'own')),
    own_key_enc       bytea,
    own_key_provider  text CHECK (own_key_provider IN ('anthropic', 'openai', 'google', 'xai')),
    own_key_hint      text CHECK (length(own_key_hint) <= 8),
    -- A cap on spend through PartTrail's keys, in US dollars per calendar month.
    monthly_limit_usd numeric(10, 2) NOT NULL DEFAULT 25 CHECK (monthly_limit_usd >= 0),
    consented_by      uuid,
    consented_at      timestamptz,
    updated_at        timestamptz NOT NULL DEFAULT now(),
    CHECK (key_source = 'platform' OR own_key_enc IS NOT NULL),
    CHECK (NOT enabled OR consented_at IS NOT NULL)
);
ALTER TABLE ai_settings ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON ai_settings
    USING (tenant_id = current_tenant_id())
    WITH CHECK (tenant_id = current_tenant_id());
REVOKE ALL ON ai_settings FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON ai_settings TO parttrail_app;

-- Every model call: what it was for, how big, and what it cost. No prompt or answer text.
CREATE TABLE ai_usage (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id     uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    user_id       uuid,
    occurred_at   timestamptz NOT NULL DEFAULT now(),
    purpose       text NOT NULL CHECK (length(purpose) BETWEEN 1 AND 40),
    provider      text NOT NULL,
    model         text NOT NULL,
    key_source    text NOT NULL CHECK (key_source IN ('platform', 'own')),
    input_tokens  integer NOT NULL CHECK (input_tokens >= 0),
    output_tokens integer NOT NULL CHECK (output_tokens >= 0),
    cost_usd      numeric(12, 6) NOT NULL CHECK (cost_usd >= 0),
    duration_ms   integer NOT NULL CHECK (duration_ms >= 0),
    ok            boolean NOT NULL
);
CREATE INDEX ai_usage_month ON ai_usage (tenant_id, occurred_at DESC);
ALTER TABLE ai_usage ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON ai_usage
    USING (tenant_id = current_tenant_id())
    WITH CHECK (tenant_id = current_tenant_id());
REVOKE ALL ON ai_usage FROM PUBLIC;
GRANT SELECT, INSERT ON ai_usage TO parttrail_app;
