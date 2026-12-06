-- What the AI assistant may read: a schema of plain views over the company's data, and nothing
-- else. The assistant's SQL runs as parttrail_ai_reader in a read-only transaction with
-- search_path = ai, so table names resolve to these views.
--
-- Layers, each enough on its own to stop the common mistakes:
--   * row-level security: the views are security_invoker, so the base tables' tenant policies
--     apply to the reader exactly as to the app;
--   * column grants: the reader can read only the columns below (no emails, phone numbers,
--     memos, QuickBooks ids or anything sealed) and can change nothing;
--   * the SQL checker in app/ai/sqlguard.py: one SELECT, approved functions only, no other
--     schemas, and only the views the person's role may see.

CREATE SCHEMA ai;
REVOKE ALL ON SCHEMA ai FROM PUBLIC;
GRANT USAGE ON SCHEMA ai TO parttrail_ai_reader;

GRANT SELECT (tenant_id, id, display_name, company_name, billing_city, billing_region, balance,
              active) ON customers TO parttrail_ai_reader;
GRANT SELECT (tenant_id, id, display_name, company_name, balance, active)
    ON vendors TO parttrail_ai_reader;
GRANT SELECT (tenant_id, id, name, description, type, unit_price, purchase_cost, qty_on_hand,
              reorder_point, active, part_number) ON items TO parttrail_ai_reader;
GRANT SELECT (tenant_id, id, doc_type, doc_number, customer_id, txn_date, due_date, total,
              tax_total, balance, currency, exchange_rate) ON sales_documents TO parttrail_ai_reader;
GRANT SELECT (tenant_id, document_id, item_id, description, qty, unit_price, amount)
    ON sales_lines TO parttrail_ai_reader;
GRANT SELECT (tenant_id, id, doc_type, doc_number, vendor_id, payee_name, payment_method,
              txn_date, due_date, total, tax_total, balance, currency, exchange_rate)
    ON purchase_documents TO parttrail_ai_reader;
GRANT SELECT (tenant_id, document_id, item_id, account_name, description, qty, unit_cost, amount)
    ON purchase_lines TO parttrail_ai_reader;
GRANT SELECT (tenant_id, id, payment_type, customer_id, vendor_id, txn_date, total, currency,
              exchange_rate, payment_method) ON payments TO parttrail_ai_reader;

CREATE VIEW ai.parts WITH (security_invoker = true) AS
SELECT id, part_number, name, description, type::text AS type, unit_price AS list_price,
       qty_on_hand, reorder_point, active
FROM public.items;

CREATE VIEW ai.part_costs WITH (security_invoker = true) AS
SELECT id AS part_id, purchase_cost AS cost FROM public.items;

CREATE VIEW ai.customers WITH (security_invoker = true) AS
SELECT id, display_name AS name, company_name AS company, billing_city AS city,
       billing_region AS region, active
FROM public.customers;

CREATE VIEW ai.customer_balances WITH (security_invoker = true) AS
SELECT id AS customer_id, balance FROM public.customers;

CREATE VIEW ai.sales_docs WITH (security_invoker = true) AS
SELECT id, doc_type::text AS doc_type, doc_number, customer_id, txn_date, due_date, total,
       tax_total, balance, currency, exchange_rate,
       round(total * exchange_rate, 2) AS total_home, round(balance * exchange_rate, 2) AS balance_home
FROM public.sales_documents;

CREATE VIEW ai.sales_lines WITH (security_invoker = true) AS
SELECT l.document_id, d.doc_type::text AS doc_type, d.doc_number, d.txn_date, d.customer_id,
       l.item_id AS part_id, l.description, l.qty, l.unit_price, l.amount, d.currency,
       round(l.amount * d.exchange_rate, 2) AS amount_home
FROM public.sales_lines l
JOIN public.sales_documents d ON d.tenant_id = l.tenant_id AND d.id = l.document_id;

CREATE VIEW ai.vendors WITH (security_invoker = true) AS
SELECT id, display_name AS name, company_name AS company, balance, active FROM public.vendors;

CREATE VIEW ai.purchase_docs WITH (security_invoker = true) AS
SELECT id, doc_type::text AS doc_type, doc_number, vendor_id, payee_name, payment_method,
       txn_date, due_date, total, tax_total, balance, currency, exchange_rate,
       round(total * exchange_rate, 2) AS total_home, round(balance * exchange_rate, 2) AS balance_home
FROM public.purchase_documents;

CREATE VIEW ai.purchase_lines WITH (security_invoker = true) AS
SELECT l.document_id, d.doc_type::text AS doc_type, d.txn_date, d.vendor_id, l.item_id AS part_id,
       l.account_name AS account, l.description, l.qty, l.unit_cost, l.amount, d.currency,
       round(l.amount * d.exchange_rate, 2) AS amount_home
FROM public.purchase_lines l
JOIN public.purchase_documents d ON d.tenant_id = l.tenant_id AND d.id = l.document_id;

CREATE VIEW ai.payments WITH (security_invoker = true) AS
SELECT id, payment_type::text AS payment_type, customer_id, vendor_id, txn_date, total, currency,
       round(total * exchange_rate, 2) AS total_home, payment_method
FROM public.payments;

GRANT SELECT ON ALL TABLES IN SCHEMA ai TO parttrail_ai_reader;
