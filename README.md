# Softline AI Agent — подготовка базы знаний и товарного каталога (Hackathon)

Публичный репозиторий с техническими компонентами подготовки данных для интеллектуального консультанта службы поддержки интернет-магазина Softline.

В репозитории собраны исходные скрипты сбора справочной информации, нормализованная база знаний, пайплайн конвертации XML-каталога в PostgreSQL и SQL-схема с поисковыми функциями для интеграции через MCP.

> В соответствии с правилами публикации в репозиторий не включены реальные товарные выгрузки, дампы БД, учётные данные и внутренние инструменты разработки.

---

## Какие задачи решает Softline AI Agent

- Консультирование клиентов по условиям покупки, оплаты, доставки, работе с личным кабинетом, Softline ID и подписками на основе верифицированной базы знаний.
- Поиск программного обеспечения и лицензий по товарному каталогу (точное совпадение, полнотекстовый поиск на русском языке, триграммный нечёткий поиск с учётом опечаток, фильтрация по категории, цене и наличию).
- Получение детальной спецификации товара (характеристики `JSONB`, URL, ценовые примечания и условия поставки).
- Разделение справочных контуров разных сервисов (`store.softline.ru`, Softline Checkout / Payments, Allsoft) без смешивания правил.

---

## Общая архитектура решения

```text
[Публичные страницы справки]               [Товарный фид Mindbox XML]
   (docs.softline.com,                        (локальная выгрузка,
    store.softline.ru/delivery_info/)          не публикуется в Git)
               │                                        │
               ▼                                        ▼
     web-crawler (Node.js)                   catalog-import (Python)
   (Cheerio + опц. Playwright)             convert.py -> export_csv.py
               │                                        │
               ▼                                        ▼
      knowledge-base (*.md)                 import_products_to_supabase.py
   (нормализованная БЗ для RAG)              (psycopg 3 COPY -> UPSERT)
               │                                        │
               ▼                                        ▼
      RAG / MCP Документы                     PostgreSQL на Debian
   (эмбеддинги Gemini)                   (products + search_products /
                                          get_product_details)
               │                                        │
               └───────────────────┬────────────────────┘
                                   ▼
                 ROBIN RoboVoice V3 (диалоговый агент)
                       LLM: Qwen / Gemini + MCP
```

---

## Технологический стек

- **Диалоговая платформа:** ROBIN RoboVoice V3
- **Языковые модели и эмбеддинги:** Qwen и Gemini
- **Сбор данных (Web Crawler):** Node.js (20.18.1+), Cheerio, опционально Playwright
- **Конвертация и импорт каталога:** Python (3.11+), `xml.etree.ElementTree.iterparse`, `psycopg` 3
- **База данных:** PostgreSQL (Debian), расширение `pg_trgm`, GIN-индексы (FTS + триграммы)
- **Протокол подключения данных к агенту:** MCP (Model Context Protocol) — подключение базы знаний и SQL-инструментов PostgreSQL

---

## Подготовка базы знаний (`knowledge-base/`)

Итоговая база знаний сформирована из публичных справочных разделов и очищена для стабильной работы в RAG:

- Удалена декоративная Markdown-разметка (`**`, `#`, `* `), чтобы фрагменты не провоцировали лишнее форматирование в ответах голосового и чат-агента.
- Записи структурированы по схеме `knowledge-base/kb_schema.json` и классифицированы по `knowledge-base/knowledge_taxonomy.md` (продукт, аудитория, область поиска).
- Подготовленные файлы `01_*.md` — `07_*.md` покрывают магазин `store.softline.ru`, Softline ID, личный кабинет, подписки, эксплуатацию облачных продуктов, Softline Checkout/Payments и маркетплейс Allsoft.

---

## Web Crawler (`web-crawler/`)

Скрипт `web-crawler/softline_site_crawler.js` собирает публичную справочную информацию строго в заданных границах:

1. `https://docs.softline.com/ru-ru` — рекурсивный обход только в пределах `/ru-ru` на основе главной страницы и sitemap.
2. `https://store.softline.ru/delivery_info/` — загрузка единственной страницы оплаты и доставки без перехода по ссылкам каталога и корзины.

Основные возможности:
- Потоковый обход с ограничением параллельности (`--concurrency`), задержкой (`--delay-ms`), повторами (`--retries`) и защитным лимитом страниц (`--max-pages`).
- Извлечение заголовков, метаданных, очищенного текста, списков, таблиц, хлебных крошек и `json_ld`.
- Режим `--browser auto|on|off` с опциональным fallback на Playwright для SPA-страниц (без обхода CAPTCHA или ограничений доступа).

---

## Преобразование XML-каталога и импорт (`catalog-import/`)

Пайплайн состоит из двух этапов:

1. **Конвертация XML -> CSV (`scripts/convert.py`, `scripts/export_csv.py`):**
   - Определение обычного XML или `.gz` по сигнатуре файла.
   - Потоковый разбор через `iterparse` в два прохода: сначала построение дерева категорий (`category_name`, `category_path`) и обнаружение всех параметров, затем запись CSV.
   - Динамические колонки `param__<имя>__<хеш>`, сохранение повторяющихся значений характеристик и единиц измерения (`unit`) в компактных JSON-массивах без потери данных.
   - Формирование JSON-отчёта качества и атомарная замена итоговых файлов только после успешного разбора.
2. **Загрузка CSV -> PostgreSQL (`scripts/import_products_to_supabase.py`, `scripts/verify_supabase_import.py`):**
   - Потоковая загрузка через `psycopg` 3 `COPY` во временную `UNLOGGED`-таблицу `public.products_staging`.
   - Атомарный `UPSERT` в `public.products` в рамках одной транзакции (при сбое основная таблица не повреждается).
   - Фиксация каждого запуска и ошибок в журнале `public.catalog_import_runs`.
   - Целевой режим по умолчанию: `--target debian` (использует `DEBIAN_DATABASE_URL`).

---

## Структура PostgreSQL (`database/`)

База данных разворачивается на стандартном PostgreSQL (Debian) без привязки к проприетарным облачным расширениям.

Таблицы (`database/migrations/01_schema.sql`):
- `public.products` — основной каталог товаров (`id`, `group_id`, `available`, `name`, `vendor`, `product_url`, `price`, `oldprice`, `currency`, `category_id`, `category_name`, `category_path`, `params JSONB`, `params_search_text`, `updated_at` и др.).
- `public.products_staging` (`UNLOGGED`) — буферная таблица для быстрого `COPY`.
- `public.catalog_import_runs` — аудит запусков импорта (`status`: `running` / `success` / `failed`).

Индексы на `public.products`:
- `idx_products_available_price` — B-tree по `(available, price)`.
- `idx_products_name_lower` — B-tree по `lower(name)`.
- `idx_products_name_trgm` — GIN (`gin_trgm_ops`) по `name` для `ILIKE` и опечаток.
- `idx_products_category_trgm` — GIN (`gin_trgm_ops`) по `category_path`.
- `idx_products_fts` — GIN полнотекстовый индекс (`russian`) по `name`, `vendor`, `category_path` и `params_search_text`.

Роли (`database/migrations/03_permissions.sql`):
- `robovoice_reader` — только `SELECT` на `public.products` и `EXECUTE` на поисковых функциях (используется MCP-подключением агента).
- `softline_importer` — права на загрузку и обновление каталога.

---

## Поисковые функции (`database/functions/02_functions.sql`)

Обе функции созданы с `SECURITY INVOKER` и фиксированным `search_path = public, pg_temp`:

- **`public.search_products(p_query, p_category, p_min_price, p_max_price, p_available, p_limit)`**
  Объединяет 4 индексированные ветки поиска с дедупликацией по `id` и ранжированием:
  1. Просмотр по фильтрам без текстового запроса.
  2. Точное совпадение по `id` или `lower(name)`.
  3. Русский полнотекстовый поиск (`websearch_to_tsquery('russian', ...)`).
  4. Триграммный поиск (`ILIKE`, `%`, `<%`) при частичном вводе и опечатках.
  Возвращает до 25 записей и формирует поле `business_note` (например, предупреждение при `price = 0` или `available = false`).

- **`public.get_product_details(p_product_id)`**
  Возвращает полную карточку товара по `id`, включая `description`, `params` (`JSONB`) и `business_note`.

Подготовленная база PostgreSQL подключается как источник товарных данных для интеллектуального консультанта в ROBIN RoboVoice V3 через **MCP** (`AI -> MCP -> База данных`).

---

## Установка зависимостей и запуск

### 1. Web Crawler

```bash
cd web-crawler
npm install
npm test
npm start -- --source delivery --concurrency 1 --delay-ms 700
```

### 2. Конвертер и импортер каталога

```bash
cd catalog-import
pip install -r requirements.txt
python -m unittest discover -s tests -v
```

### 3. База данных PostgreSQL (Debian)

Выполните SQL-скрипты в указанном порядке (через `psql` или pgAdmin 4 Query Tool) в базе `app`:
1. `database/migrations/00_preflight.sql`
2. `database/migrations/01_schema.sql`
3. `database/functions/02_functions.sql`
4. `database/migrations/03_permissions.sql` (после выполнения задайте пароли ролям `robovoice_reader` и `softline_importer`)
5. `database/migrations/04_verify.sql`

---

## Пример работы с тестовыми данными

В `catalog-import/examples/synthetic-feed.xml` включён синтетический фид:

```bash
cd catalog-import
python scripts/convert.py --input examples/synthetic-feed.xml --output output/test_products.csv
python scripts/import_products_to_supabase.py --csv output/test_products.csv --dry-run
```

В `web-crawler/example-export.json` приведён пример структуры выходного JSON краулера без реальной выгрузки.

---

## Текущие ограничения проекта

- Реальные товарные выгрузки, дампы PostgreSQL и диалоговые сценарии не включены в репозиторий по соображениям конфиденциальности.
- Нагрузочное тестирование и фактический прогон поиска зависят от развёртывания PostgreSQL на целевом сервере Debian и загрузки каталога.
- Тексты справочных материалов в `knowledge-base/` получены с публичных страниц Softline и предназначены для демонстрации структуры БЗ в рамках хакатона; вопросы их дальнейшего коммерческого или публичного распространения требуют отдельного согласования с правообладателем.
- Лицензия репозитория не задана автоматически и подлежит отдельному согласованию.

---

## Диалоговые сценарии RoboVoice V3 (`scenarios/`)

- `scenarios/SCENARIO-002.json` — экспорт переработанного диалогового сценария для **ROBIN RoboVoice V3** (`scriptv3`): 25 нод, 59 связей, 28 интентов, маршрутизация по 8 намерениям (включая раздельные ветки `PROCUREMENT` и `COMMERCIAL`), обработка тишины/ошибок (`NodeEventNoTransition`, `NodeEventMaxCycles`) и задел под подключение БЗ и MCP PostgreSQL.
- `scenarios/SCENARIO-003.json` — третья версия диалогового сценария для **ROBIN RoboVoice V3** (`scriptv3`).
- `scenarios/SCENARIO-003_FIXED.json` — исправленная версия третьего диалогового сценария для **ROBIN RoboVoice V3** (`scriptv3`).
