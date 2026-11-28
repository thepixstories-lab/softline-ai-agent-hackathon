# Импорт товарного каталога (XML -> CSV -> PostgreSQL)

Набор потоковых Python-скриптов для преобразования товарного фида в формате Mindbox XML (`.xml` или `.xml.gz`) в нормализованный CSV и загрузки в PostgreSQL на Debian.

## Состав

- `scripts/convert.py` — потоковый CLI-конвертер и профилировщик XML (`xml.etree.ElementTree.iterparse`), автоопределение gzip по сигнатуре.
- `scripts/export_csv.py` — построение дерева категорий (`category_name`, `category_path`), динамическое извлечение `param` (включая повторяющиеся значения и `unit`), безопасная запись CSV и JSON-отчёта качества.
- `scripts/import_products_to_supabase.py` — потоковый загрузчик CSV в PostgreSQL через `psycopg` 3 (`COPY` в `UNLOGGED` `products_staging` + атомарный `UPSERT` в `products` + аудит в `catalog_import_runs`). По умолчанию использует `--target debian` и переменную окружения `DEBIAN_DATABASE_URL`.
- `scripts/verify_supabase_import.py` — независимая сверка загруженной таблицы `public.products` с исходным CSV и проверка планов выполнения `search_products()` / `get_product_details()`.
- `examples/synthetic-feed.xml` — синтетический тестовый фид для локальной проверки без реальных данных.
- `tests/` — модульные тесты конвертера и импортера на синтетических данных.

## Установка зависимостей

Требуется Python 3.11+.

```bash
pip install -r requirements.txt
```

(Для запуска только конвертации XML -> CSV внешние зависимости не требуются, используется стандартная библиотека Python.)

## Запуск на синтетических данных

1. Конвертация синтетического XML в CSV:

```bash
python scripts/convert.py --input examples/synthetic-feed.xml --output output/synthetic_products.csv
```

2. Локальная проверка CSV без подключения к БД (`--dry-run`):

```bash
python scripts/import_products_to_supabase.py --csv output/synthetic_products.csv --dry-run
```

3. Загрузка в PostgreSQL (Debian):

```bash
export DEBIAN_DATABASE_URL="postgresql://softline_importer:PASSWORD@HOST:5432/app"
python scripts/import_products_to_supabase.py --csv output/synthetic_products.csv --target debian --min-rows 1
python scripts/verify_supabase_import.py --csv output/synthetic_products.csv --target debian --expected-rows 1
```

## Тестирование

```bash
python -m unittest discover -s tests -v
```
