-- POSTGRESQL-003 (Debian): 03_permissions.sql
-- Standard PostgreSQL GRANT/REVOKE model (no Supabase anon/authenticated roles, no hardcoded passwords).
-- Compatible with pgAdmin 4 Query Tool. Safe to re-run.
--
-- IMPORTANT: After running this script, set strong passwords for robovoice_reader and softline_importer
-- via pgAdmin 4 GUI: Login/Group Roles -> Properties -> Definition -> Password.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'robovoice_reader') THEN
        CREATE ROLE robovoice_reader WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'softline_importer') THEN
        CREATE ROLE softline_importer WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
    END IF;
END
$$;

-- Restrict public schema creation & default function execution
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO robovoice_reader;
GRANT USAGE ON SCHEMA public TO softline_importer;

REVOKE ALL ON public.products FROM PUBLIC;
REVOKE ALL ON public.products_staging FROM PUBLIC;
REVOKE ALL ON public.catalog_import_runs FROM PUBLIC;

REVOKE ALL ON FUNCTION public.search_products(TEXT, TEXT, NUMERIC, NUMERIC, BOOLEAN, INTEGER) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.get_product_details(TEXT) FROM PUBLIC;

-- 1. RoboVoice V3 read-only role: SELECT on products + EXECUTE on search/detail functions only
GRANT SELECT ON public.products TO robovoice_reader;
GRANT EXECUTE ON FUNCTION public.search_products(TEXT, TEXT, NUMERIC, NUMERIC, BOOLEAN, INTEGER) TO robovoice_reader;
GRANT EXECUTE ON FUNCTION public.get_product_details(TEXT) TO robovoice_reader;

-- 2. Importer role: least-privilege grants required by import_products_to_supabase.py
GRANT SELECT, INSERT, UPDATE, DELETE ON public.products TO softline_importer;
GRANT SELECT, INSERT, TRUNCATE ON public.products_staging TO softline_importer;
GRANT SELECT, INSERT, UPDATE ON public.catalog_import_runs TO softline_importer;
GRANT USAGE, SELECT ON SEQUENCE public.catalog_import_runs_run_id_seq TO softline_importer;

-- Optional: If RoboVoice V3 already connects under another existing role (e.g. "robovoice_app"),
-- grant it the same read-only rights by uncommenting and replacing <existing_role>:
-- GRANT USAGE ON SCHEMA public TO <existing_role>;
-- GRANT SELECT ON public.products TO <existing_role>;
-- GRANT EXECUTE ON FUNCTION public.search_products(TEXT, TEXT, NUMERIC, NUMERIC, BOOLEAN, INTEGER) TO <existing_role>;
-- GRANT EXECUTE ON FUNCTION public.get_product_details(TEXT) TO <existing_role>;
