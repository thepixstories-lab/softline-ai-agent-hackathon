# Структура PostgreSQL (Debian)

SQL-скрипты развёртывания товарного каталога на стандартном PostgreSQL (Debian). Скрипты совместимы как с `psql`, так и с pgAdmin 4 Query Tool (без метакоманд `\connect` и без захардкоженных паролей).

## Порядок выполнения

1. `migrations/00_preflight.sql` — read-only проверка окружения, базы `app` и доступности расширения `pg_trgm`.
2. `migrations/01_schema.sql` — создание расширения `pg_trgm`, таблиц `public.products`, `public.products_staging` (`UNLOGGED`), `public.catalog_import_runs` и 5 индексов (`idx_products_available_price`, `idx_products_name_lower`, `idx_products_name_trgm`, `idx_products_category_trgm`, `idx_products_fts`).
3. `functions/02_functions.sql` — создание функций `public.search_products(...)` и `public.get_product_details(...)` с `SECURITY INVOKER` и фиксированным `search_path = public, pg_temp`.
4. `migrations/03_permissions.sql` — создание ролей `robovoice_reader` (только чтение и вызов функций) и `softline_importer` (загрузка каталога) с принципом наименьших привилегий. Пароли задаются администратором отдельно.
5. `migrations/04_verify.sql` — read-only проверка таблиц, индексов, функций и прав доступа.
6. `migrations/05_performance.sql` — замер размеров таблиц/индексов и `EXPLAIN (ANALYZE, BUFFERS)` по веткам поиска.

## Интеграция с MCP

После развёртывания базы данных в контуре ROBIN RoboVoice V3 (`AI -> MCP -> База данных`) подключаются два SQL-инструмента под ролью `robovoice_reader`:

- `search_products`: `SELECT * FROM public.search_products(:query, :category, :min_price, :max_price, :available, :limit);`
- `get_product_details`: `SELECT * FROM public.get_product_details(:product_id);`
