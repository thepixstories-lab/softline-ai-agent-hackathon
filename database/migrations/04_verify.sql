-- POSTGRESQL-003 (Debian): 04_verify.sql
-- Read-only post-deployment verification. Safe on empty or populated database (never uses ::regclass blindly).
-- Compatible with pgAdmin 4 Query Tool.

-- 1. Server, DB, current role, and pg_trgm check
SELECT
    version() AS postgresql_version,
    current_database() AS current_db,
    current_user AS current_role,
    (SELECT extversion FROM pg_extension WHERE extname = 'pg_trgm') AS pg_trgm_version;

-- 2. Verify Simple Architecture (exactly 3 tables in public, staging is UNLOGGED, RLS disabled)
SELECT
    c.relname AS table_name,
    CASE c.relpersistence WHEN 'u' THEN 'UNLOGGED' WHEN 'p' THEN 'PERMANENT' ELSE c.relpersistence::text END AS persistence,
    c.relrowsecurity AS rls_enabled
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relkind = 'r'
ORDER BY c.relname;

-- 3. Verify columns and types on public.products
SELECT column_name, data_type, is_nullable, column_default
FROM information_schema.columns
WHERE table_schema = 'public' AND table_name = 'products'
ORDER BY ordinal_position;

-- 4. Safely verify PRIMARY KEY and CHECK constraints (returns 0 rows if tables do not exist yet)
SELECT
    c.relname AS table_name,
    con.conname AS constraint_name,
    con.contype AS constraint_type,
    pg_get_constraintdef(con.oid) AS definition
FROM pg_constraint con
JOIN pg_class c ON c.oid = con.conrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relname IN ('products', 'catalog_import_runs')
ORDER BY c.relname, con.contype, con.conname;

-- 5. Verify indexes on public.products
SELECT indexname, indexdef
FROM pg_indexes
WHERE schemaname = 'public' AND tablename = 'products'
ORDER BY indexname;

-- 6. Verify functions, return columns, SECURITY INVOKER (prosecdef = false), and search_path
SELECT
    p.proname,
    pg_get_function_identity_arguments(p.oid) AS args,
    pg_get_function_result(p.oid) AS returns_table,
    p.prosecdef AS is_security_definer,
    p.proconfig AS function_config
FROM pg_proc p
JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE n.nspname = 'public' AND p.proname IN ('search_products', 'get_product_details')
ORDER BY p.proname;

-- 7. Verify table privileges and function EXECUTE grants for robovoice_reader and softline_importer
SELECT grantee, table_name, privilege_type
FROM information_schema.table_privileges
WHERE table_schema = 'public'
  AND grantee IN ('robovoice_reader', 'softline_importer', 'PUBLIC')
ORDER BY grantee, table_name, privilege_type;

SELECT routine_name, grantee, privilege_type
FROM information_schema.routine_privileges
WHERE routine_schema = 'public'
  AND routine_name IN ('search_products', 'get_product_details')
ORDER BY routine_name, grantee;
