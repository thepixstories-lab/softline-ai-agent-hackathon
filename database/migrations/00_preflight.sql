-- POSTGRESQL-003 (Debian): 00_preflight.sql
-- Read-only preflight check. Safe to run in pgAdmin 4 Query Tool on an empty or partially initialized database.
-- Does NOT modify any objects or data.

-- 1. Server, database, and current role context
SELECT
    version() AS postgresql_version,
    current_database() AS current_db,
    current_user AS current_role,
    session_user AS session_role;

-- 2. Check pg_trgm availability and installation status
SELECT
    a.name AS extension_name,
    a.default_version,
    e.extversion AS installed_version,
    (e.extname IS NOT NULL) AS is_installed
FROM pg_available_extensions a
LEFT JOIN pg_extension e ON e.extname = a.name
WHERE a.name = 'pg_trgm';

-- 3. Check existing tables in schema public (should be empty before first deploy; no robovoice_connection_test)
SELECT
    c.relname AS table_name,
    CASE c.relpersistence WHEN 'u' THEN 'UNLOGGED' WHEN 'p' THEN 'PERMANENT' ELSE c.relpersistence::text END AS persistence,
    c.relrowsecurity AS rls_enabled
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relkind = 'r'
ORDER BY c.relname;

-- 4. Check existing target functions (if any)
SELECT
    p.proname AS function_name,
    pg_get_function_identity_arguments(p.oid) AS args,
    pg_get_function_result(p.oid) AS returns_table
FROM pg_proc p
JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE n.nspname = 'public' AND p.proname IN ('search_products', 'get_product_details')
ORDER BY p.proname;

-- 5. Check existing target roles
SELECT
    rolname,
    rolcanlogin,
    rolsuper,
    rolcreatedb,
    rolcreaterole
FROM pg_roles
WHERE rolname IN ('robovoice_reader', 'softline_importer')
ORDER BY rolname;
