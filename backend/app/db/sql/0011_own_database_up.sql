-- Each company now has a database of its own. Finding a company by subdomain or by QuickBooks
-- realm happens in the platform directory, so the lookups that used to search across companies
-- inside this database go. (Row-level security stays as a second line of defence.)
DROP FUNCTION tenant_id_for_slug(text);
DROP FUNCTION tenant_id_for_realm(bytea);
