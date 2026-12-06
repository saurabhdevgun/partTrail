DROP SCHEMA ai CASCADE;
REVOKE SELECT ON customers, vendors, items, sales_documents, sales_lines, purchase_documents,
    purchase_lines, payments FROM parttrail_ai_reader;
