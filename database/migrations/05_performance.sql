-- POSTGRESQL-003 (Debian): 05_performance.sql
-- Run in pgAdmin 4 Query Tool AFTER importing catalog data.
-- Includes both function timing checks AND direct EXPLAIN (ANALYZE, BUFFERS) on underlying indexed SQL queries
-- (because EXPLAIN on a PL/pgSQL function only shows the outer Function Scan).

-- 1. Relation, index, and database sizes
SELECT
    pg_size_pretty(pg_table_size('public.products')) AS products_table_size,
    pg_size_pretty(pg_indexes_size('public.products')) AS products_indexes_size,
    pg_size_pretty(pg_total_relation_size('public.products')) AS products_total_size,
    pg_size_pretty(pg_database_size(current_database())) AS database_total_size;

-- 2. Function-level execution timing (Function Scan outer plan)
EXPLAIN (ANALYZE, BUFFERS)
SELECT * FROM public.search_products('504', NULL, NULL, NULL, NULL, 10);

EXPLAIN (ANALYZE, BUFFERS)
SELECT * FROM public.search_products('Adobe InCopy', NULL, NULL, NULL, NULL, 10);

EXPLAIN (ANALYZE, BUFFERS)
SELECT * FROM public.get_product_details('504');

-- 3. Direct SQL EXPLAIN (ANALYZE, BUFFERS) for each internal search branch to verify real index usage

-- Branch A: Exact ID (expects Index Scan using products_pkey)
EXPLAIN (ANALYZE, BUFFERS)
SELECT id, name, price, available
FROM public.products
WHERE id = '504';

-- Branch B: Exact case-insensitive name (expects Index Scan using idx_products_name_lower)
EXPLAIN (ANALYZE, BUFFERS)
SELECT id, name, price, available
FROM public.products
WHERE lower(name) = lower('Adobe Systems Adobe InCopy CC (лицензии для коммерческих организаций), лицензия, 12 мес.');

-- Branch C: Partial name ILIKE (expects Bitmap Index Scan using idx_products_name_trgm)
EXPLAIN (ANALYZE, BUFFERS)
SELECT id, name, price, available
FROM public.products
WHERE name ILIKE '%InCopy%'
LIMIT 10;

-- Branch D: Fuzzy / typo search (expects Bitmap Index Scan using idx_products_name_trgm)
EXPLAIN (ANALYZE, BUFFERS)
SELECT id, name, similarity(name, 'Адобе ИнКопи') AS sim
FROM public.products
WHERE name % 'Адобе ИнКопи' OR 'Адобе ИнКопи' <% name
ORDER BY sim DESC
LIMIT 10;

-- Branch E: Russian FTS + params_search_text (expects Bitmap Index Scan using idx_products_fts)
EXPLAIN (ANALYZE, BUFFERS)
SELECT id, name, price
FROM public.products
WHERE to_tsvector('russian', coalesce(name, '') || ' ' || coalesce(vendor, '') || ' ' || coalesce(category_path, '') || ' ' || coalesce(params_search_text, ''))
      @@ websearch_to_tsquery('russian', 'VIP подписка')
LIMIT 10;

-- Branch F: Combined filters (category_path + available + price range)
EXPLAIN (ANALYZE, BUFFERS)
SELECT id, name, price, available, category_path
FROM public.products
WHERE category_path ILIKE '%Текстовые редакторы%'
  AND available = TRUE
  AND price BETWEEN 1000 AND 100000
LIMIT 10;
