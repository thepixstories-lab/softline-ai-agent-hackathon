-- POSTGRESQL-003 (Debian): 01_schema.sql
-- Simple Architecture for standard Debian PostgreSQL (3 tables only, no RLS, no Supabase-specific roles).
-- Compatible with pgAdmin 4 Query Tool. Safe to re-run (idempotent).

CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- 1. Main product catalog
CREATE TABLE IF NOT EXISTS public.products (
    id TEXT PRIMARY KEY,
    group_id TEXT,
    available BOOLEAN NOT NULL DEFAULT FALSE,
    name TEXT NOT NULL,
    vendor TEXT,
    vendor_url TEXT,
    vendor_code TEXT,
    product_url TEXT NOT NULL,
    price NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
    oldprice NUMERIC(14, 2),
    currency TEXT NOT NULL DEFAULT 'RUR',
    category_id TEXT NOT NULL,
    category_name TEXT NOT NULL,
    category_path TEXT NOT NULL,
    picture TEXT,
    delivery BOOLEAN NOT NULL DEFAULT FALSE,
    pickup BOOLEAN NOT NULL DEFAULT FALSE,
    description TEXT,
    sales_notes TEXT,
    params JSONB NOT NULL DEFAULT '{}'::jsonb,
    params_search_text TEXT NOT NULL DEFAULT '',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_products_id_nonempty CHECK (btrim(id) <> ''),
    CONSTRAINT chk_products_name_nonempty CHECK (btrim(name) <> ''),
    CONSTRAINT chk_products_price_nonnegative CHECK (price >= 0)
);

-- 2. UNLOGGED staging table for fast COPY & atomic UPSERT
-- Note: If PostgreSQL crashes mid-import, UNLOGGED data is truncated automatically;
-- the importer runs TRUNCATE TABLE public.products_staging at the start of every run.
CREATE UNLOGGED TABLE IF NOT EXISTS public.products_staging (
    id TEXT NOT NULL,
    group_id TEXT,
    available BOOLEAN NOT NULL DEFAULT FALSE,
    name TEXT NOT NULL,
    vendor TEXT,
    vendor_url TEXT,
    vendor_code TEXT,
    product_url TEXT NOT NULL,
    price NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
    oldprice NUMERIC(14, 2),
    currency TEXT NOT NULL DEFAULT 'RUR',
    category_id TEXT NOT NULL,
    category_name TEXT NOT NULL,
    category_path TEXT NOT NULL,
    picture TEXT,
    delivery BOOLEAN NOT NULL DEFAULT FALSE,
    pickup BOOLEAN NOT NULL DEFAULT FALSE,
    description TEXT,
    sales_notes TEXT,
    params JSONB NOT NULL DEFAULT '{}'::jsonb,
    params_search_text TEXT NOT NULL DEFAULT ''
);

-- 3. Catalog import audit log
CREATE TABLE IF NOT EXISTS public.catalog_import_runs (
    run_id BIGSERIAL PRIMARY KEY,
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at TIMESTAMPTZ,
    status TEXT NOT NULL,
    source_file TEXT,
    connection_mode TEXT,
    rows_read INTEGER NOT NULL DEFAULT 0,
    rows_loaded INTEGER NOT NULL DEFAULT 0,
    rows_upserted INTEGER NOT NULL DEFAULT 0,
    rows_deleted INTEGER NOT NULL DEFAULT 0,
    unit_values_count INTEGER NOT NULL DEFAULT 0,
    repeated_param_rows INTEGER NOT NULL DEFAULT 0,
    error_message TEXT,
    CONSTRAINT chk_catalog_import_runs_status CHECK (status IN ('running', 'success', 'failed'))
);

-- Indexes aligned strictly with actual search_products() & get_product_details() queries:
-- 1) Structured availability & price range filtering
CREATE INDEX IF NOT EXISTS idx_products_available_price
    ON public.products (available, price);

-- 2) Exact case-insensitive name match: lower(p.name) = lower(v_q)
CREATE INDEX IF NOT EXISTS idx_products_name_lower
    ON public.products (lower(name));

-- 3) Trigram partial & typo-tolerant search on name (ILIKE '%...%', %, <%)
CREATE INDEX IF NOT EXISTS idx_products_name_trgm
    ON public.products USING gin (name gin_trgm_ops);

-- 4) Trigram substring filter on category_path (ILIKE '%...%')
CREATE INDEX IF NOT EXISTS idx_products_category_trgm
    ON public.products USING gin (category_path gin_trgm_ops);

-- 5) Russian Full-Text Search across name, vendor, category_path, and params_search_text
CREATE INDEX IF NOT EXISTS idx_products_fts
    ON public.products USING gin (
        to_tsvector(
            'russian',
            coalesce(name, '') || ' ' || coalesce(vendor, '') || ' ' || coalesce(category_path, '') || ' ' || coalesce(params_search_text, '')
        )
    );
