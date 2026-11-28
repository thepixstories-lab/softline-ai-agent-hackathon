-- POSTGRESQL-003 (Debian): 02_functions.sql
-- Safe function deployment for Debian PostgreSQL using SECURITY INVOKER and fixed search_path.
-- Handles 42P13 ("cannot change return type of existing function") cleanly without DROP CASCADE.
-- Compatible with pgAdmin 4 Query Tool.

BEGIN;

-- Drop only exact signatures if they exist (no CASCADE: fails with clear dependency error if anything depends on them)
DROP FUNCTION IF EXISTS public.search_products(TEXT, TEXT, NUMERIC, NUMERIC, BOOLEAN, INTEGER);
DROP FUNCTION IF EXISTS public.get_product_details(TEXT);

-- Search products using 4 indexed branches:
--   1. Filter-only browse (when p_query is NULL/empty)
--   2. Exact ID (PK) or exact case-insensitive name (idx_products_name_lower)
--   3. Russian FTS across name, vendor, category_path, and params_search_text (idx_products_fts)
--   4. Trigram partial (ILIKE) & fuzzy/typo (%, <%) match on name (idx_products_name_trgm)
CREATE FUNCTION public.search_products(
    p_query TEXT DEFAULT NULL,
    p_category TEXT DEFAULT NULL,
    p_min_price NUMERIC DEFAULT NULL,
    p_max_price NUMERIC DEFAULT NULL,
    p_available BOOLEAN DEFAULT NULL,
    p_limit INTEGER DEFAULT 10
)
RETURNS TABLE (
    id TEXT,
    name TEXT,
    vendor TEXT,
    price NUMERIC,
    oldprice NUMERIC,
    currency TEXT,
    available BOOLEAN,
    category_path TEXT,
    product_url TEXT,
    relevance_score REAL,
    business_note TEXT
)
LANGUAGE plpgsql
STABLE
SECURITY INVOKER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_q TEXT := NULLIF(btrim(p_query), '');
    v_cat TEXT := NULLIF(btrim(p_category), '');
    v_lim INTEGER := LEAST(GREATEST(COALESCE(p_limit, 10), 1), 25);
    v_min NUMERIC := CASE WHEN p_min_price IS NOT NULL AND p_min_price < 0 THEN 0 ELSE p_min_price END;
    v_max NUMERIC := CASE WHEN p_max_price IS NOT NULL AND p_max_price < 0 THEN NULL ELSE p_max_price END;
    v_tsquery TSQUERY := NULL;
BEGIN
    IF v_min IS NOT NULL AND v_max IS NOT NULL AND v_min > v_max THEN
        RETURN;
    END IF;

    IF v_q IS NOT NULL THEN
        v_tsquery := websearch_to_tsquery('russian', v_q);
    END IF;

    RETURN QUERY
    WITH candidates AS (
        -- Branch 1: Filter-only browse
        SELECT p.id, p.name, p.vendor, p.price, p.oldprice, p.currency, p.available, p.category_path, p.product_url,
               1.0::REAL AS score
        FROM public.products p
        WHERE v_q IS NULL
          AND (v_cat IS NULL OR p.category_path ILIKE '%' || v_cat || '%')
          AND (v_min IS NULL OR p.price >= v_min)
          AND (v_max IS NULL OR p.price <= v_max)
          AND (p_available IS NULL OR p.available = p_available)

        UNION ALL

        -- Branch 2: Exact ID or exact case-insensitive name
        SELECT p.id, p.name, p.vendor, p.price, p.oldprice, p.currency, p.available, p.category_path, p.product_url,
               (CASE WHEN p.id = v_q THEN 10.0 ELSE 9.0 END)::REAL AS score
        FROM public.products p
        WHERE v_q IS NOT NULL
          AND (p.id = v_q OR lower(p.name) = lower(v_q))
          AND (v_cat IS NULL OR p.category_path ILIKE '%' || v_cat || '%')
          AND (v_min IS NULL OR p.price >= v_min)
          AND (v_max IS NULL OR p.price <= v_max)
          AND (p_available IS NULL OR p.available = p_available)

        UNION ALL

        -- Branch 3: Russian FTS across name, vendor, category_path, and params_search_text
        SELECT p.id, p.name, p.vendor, p.price, p.oldprice, p.currency, p.available, p.category_path, p.product_url,
               (3.0 + ts_rank_cd(
                   to_tsvector('russian', coalesce(p.name, '') || ' ' || coalesce(p.vendor, '') || ' ' || coalesce(p.category_path, '') || ' ' || coalesce(p.params_search_text, '')),
                   v_tsquery
               ))::REAL AS score
        FROM public.products p
        WHERE v_q IS NOT NULL
          AND v_tsquery IS NOT NULL
          AND to_tsvector('russian', coalesce(p.name, '') || ' ' || coalesce(p.vendor, '') || ' ' || coalesce(p.category_path, '') || ' ' || coalesce(p.params_search_text, ''))
              @@ v_tsquery
          AND (v_cat IS NULL OR p.category_path ILIKE '%' || v_cat || '%')
          AND (v_min IS NULL OR p.price >= v_min)
          AND (v_max IS NULL OR p.price <= v_max)
          AND (p_available IS NULL OR p.available = p_available)

        UNION ALL

        -- Branch 4: Trigram partial & fuzzy/typo search on name
        SELECT p.id, p.name, p.vendor, p.price, p.oldprice, p.currency, p.available, p.category_path, p.product_url,
               (1.0 + GREATEST(similarity(p.name, v_q), word_similarity(v_q, p.name)))::REAL AS score
        FROM public.products p
        WHERE v_q IS NOT NULL
          AND (p.name ILIKE '%' || v_q || '%' OR p.name % v_q OR v_q <% p.name)
          AND (v_cat IS NULL OR p.category_path ILIKE '%' || v_cat || '%')
          AND (v_min IS NULL OR p.price >= v_min)
          AND (v_max IS NULL OR p.price <= v_max)
          AND (p_available IS NULL OR p.available = p_available)
    ),
    dedup AS (
        SELECT DISTINCT ON (c.id)
            c.id, c.name, c.vendor, c.price, c.oldprice, c.currency, c.available, c.category_path, c.product_url, c.score
        FROM candidates c
        ORDER BY c.id, c.score DESC
    )
    SELECT
        d.id,
        d.name,
        d.vendor,
        d.price,
        d.oldprice,
        d.currency,
        d.available,
        d.category_path,
        d.product_url,
        d.score AS relevance_score,
        CASE
            WHEN d.price = 0 AND NOT d.available THEN
                'Цена 0 (не считать бесплатным; уточнить стоимость и поставку у менеджера)'
            WHEN d.price = 0 THEN
                'Цена 0 (не считать бесплатным; уточнить стоимость у менеджера)'
            WHEN NOT d.available THEN
                'available=false: товар есть в каталоге, цену можно назвать, фактическую поставку подтверждает менеджер'
            ELSE
                'Доступен в каталоге'
        END AS business_note
    FROM dedup d
    ORDER BY
        d.score DESC,
        d.available DESC,
        CASE WHEN d.price > 0 THEN 0 ELSE 1 END,
        d.name ASC
    LIMIT v_lim;
END;
$$;


-- Get full product details by ID (including full params JSONB and business_note)
CREATE FUNCTION public.get_product_details(
    p_product_id TEXT
)
RETURNS TABLE (
    id TEXT,
    group_id TEXT,
    name TEXT,
    vendor TEXT,
    vendor_code TEXT,
    price NUMERIC,
    oldprice NUMERIC,
    currency TEXT,
    available BOOLEAN,
    category_path TEXT,
    description TEXT,
    picture TEXT,
    product_url TEXT,
    delivery BOOLEAN,
    pickup BOOLEAN,
    sales_notes TEXT,
    params JSONB,
    business_note TEXT
)
LANGUAGE sql
STABLE
SECURITY INVOKER
SET search_path = public, pg_temp
AS $$
    SELECT
        p.id,
        p.group_id,
        p.name,
        p.vendor,
        p.vendor_code,
        p.price,
        p.oldprice,
        p.currency,
        p.available,
        p.category_path,
        p.description,
        p.picture,
        p.product_url,
        p.delivery,
        p.pickup,
        p.sales_notes,
        p.params,
        CASE
            WHEN p.price = 0 AND NOT p.available THEN
                'Цена 0 (не считать бесплатным; уточнить стоимость и поставку у менеджера)'
            WHEN p.price = 0 THEN
                'Цена 0 (не считать бесплатным; уточнить стоимость у менеджера)'
            WHEN NOT p.available THEN
                'available=false: товар есть в каталоге, цену можно назвать, фактическую поставку подтверждает менеджер'
            ELSE
                'Доступен в каталоге'
        END AS business_note
    FROM public.products p
    WHERE p.id = NULLIF(btrim(p_product_id), '')
    LIMIT 1;
$$;

COMMIT;
-- IMPORTANT: Run 03_permissions.sql after this script to apply/restore role EXECUTE & SELECT grants.
