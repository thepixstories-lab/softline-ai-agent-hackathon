#!/usr/bin/env python3
"""Independent verification of Softline CSV vs Supabase PostgreSQL products table."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from import_products_to_supabase import ImportStats, connect_pg, iter_csv_records, load_dotenv, resolve_database_url


def verify_live_db(csv_path: Path, database_url: str, limit: int | None = None) -> dict:
    stats = ImportStats()
    csv_samples: dict[str, tuple] = {}
    sample_ids: list[str] = []
    for rec in iter_csv_records(csv_path, stats, limit=limit):
        if len(sample_ids) < 3:
            if not sample_ids or '"unit"' in rec[-2] or '","' in rec[-2]:
                if rec[0] not in csv_samples:
                    sample_ids.append(rec[0])
                    csv_samples[rec[0]] = rec

    conn, _ = connect_pg(database_url)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    COUNT(*) AS total_rows,
                    COUNT(DISTINCT id) AS unique_ids,
                    COUNT(*) FILTER (WHERE btrim(id) = '' OR id IS NULL) AS missing_ids,
                    COUNT(*) FILTER (WHERE btrim(name) = '' OR name IS NULL) AS missing_names,
                    COUNT(*) FILTER (WHERE price = 0) AS zero_price_rows,
                    COUNT(*) FILTER (WHERE available = FALSE) AS available_false_rows,
                    COUNT(*) FILTER (WHERE btrim(category_path) = '' OR category_path IS NULL) AS missing_cat_paths,
                    pg_table_size('public.products') AS table_bytes,
                    pg_indexes_size('public.products') AS indexes_bytes,
                    pg_total_relation_size('public.products') AS total_bytes
                FROM public.products
                """
            )
            row = cur.fetchone()

            cur.execute(
                """
                SELECT
                    COALESCE(SUM((
                        SELECT COUNT(*)
                        FROM jsonb_each(params) kv
                        CROSS JOIN LATERAL jsonb_array_elements(kv.value) elem
                        WHERE elem ? 'unit' AND elem->>'unit' IS NOT NULL
                    )), 0) AS unit_count,
                    COUNT(*) FILTER (WHERE EXISTS (
                        SELECT 1 FROM jsonb_each(params) kv WHERE jsonb_array_length(kv.value) > 1
                    )) AS repeated_param_rows
                FROM public.products
                """
            )
            unit_count, repeated_param_rows = cur.fetchone()

            sample_mismatches = []
            for pid in sample_ids:
                cur.execute(
                    "SELECT id, name, price::text, available, category_path, params FROM public.products WHERE id = %s",
                    (pid,),
                )
                db_row = cur.fetchone()
                csv_rec = csv_samples.get(pid)
                if not db_row or not csv_rec:
                    sample_mismatches.append(f"missing {pid}")
                    continue
                if db_row[1] != csv_rec[3] or float(db_row[2]) != float(csv_rec[8]) or db_row[3] != csv_rec[2] or db_row[4] != csv_rec[13]:
                    sample_mismatches.append(f"mismatch on {pid}")

            cur.execute("SELECT COUNT(*) FROM public.search_products('Adobe', NULL, NULL, NULL, NULL, 10)")
            search_count = cur.fetchone()[0]

            explain_plans = {}
            for label, sql, params in [
                ("exact_id", "EXPLAIN (ANALYZE, BUFFERS) SELECT * FROM public.search_products(%s, NULL, NULL, NULL, NULL, 10)", ("504",)),
                ("partial_name", "EXPLAIN (ANALYZE, BUFFERS) SELECT * FROM public.search_products(%s, NULL, NULL, NULL, NULL, 10)", ("Adobe InCopy",)),
                ("fuzzy_typo", "EXPLAIN (ANALYZE, BUFFERS) SELECT * FROM public.search_products(%s, NULL, NULL, NULL, NULL, 10)", ("Адобе ИнКопи",)),
                ("params_vip", "EXPLAIN (ANALYZE, BUFFERS) SELECT * FROM public.search_products(%s, NULL, NULL, NULL, NULL, 10)", ("VIP",)),
                ("filtered_search", "EXPLAIN (ANALYZE, BUFFERS) SELECT * FROM public.search_products(%s, %s, %s, %s, %s, 10)", ("лицензия", "Текстовые редакторы", 1000, 100000, True)),
                ("details_by_id", "EXPLAIN (ANALYZE, BUFFERS) SELECT * FROM public.get_product_details(%s)", ("504",)),
            ]:
                cur.execute(sql, params)
                explain_plans[label] = [r[0] for r in cur.fetchall()]

            return {
                "csv_rows": stats.rows_valid,
                "db_total_rows": row[0],
                "db_unique_ids": row[1],
                "db_missing_ids": row[2],
                "db_missing_names": row[3],
                "db_zero_price_rows": row[4],
                "db_available_false_rows": row[5],
                "db_missing_category_paths": row[6],
                "db_unit_values_count": int(unit_count),
                "csv_unit_values_count": stats.unit_values_count,
                "db_repeated_param_rows": int(repeated_param_rows),
                "csv_repeated_param_rows": stats.repeated_param_rows,
                "table_mb": round(row[7] / (1024 * 1024), 2),
                "indexes_mb": round(row[8] / (1024 * 1024), 2),
                "total_relation_mb": round(row[9] / (1024 * 1024), 2),
                "fits_supabase_free_500mb": row[9] < 500 * 1024 * 1024,
                "sample_mismatches": sample_mismatches,
                "search_products_adobe_hits": search_count,
                "explain_plans": explain_plans,
            }
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify Supabase products import against CSV")
    parser.add_argument("--csv", default=os.environ.get("CSV_PATH", "mindbox-converter/output/products.csv"))
    parser.add_argument("--target", choices=("debian", "supabase"), default="debian")
    parser.add_argument("--limit", type=int, default=None, help="Verify only first N CSV rows (e.g. 10000 for pilot)")
    parser.add_argument("--expected-rows", type=int, default=136040, help="Expected row count in DB (10000 for pilot)")
    parser.add_argument("--csv-only", action="store_true", help="Verify CSV metrics without DB connection")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[1]
    load_dotenv(repo_root / ".env")
    csv_path = Path(args.csv)
    if not csv_path.is_absolute():
        csv_path = repo_root / csv_path

    if args.csv_only:
        stats = ImportStats()
        for _ in iter_csv_records(csv_path, stats, limit=args.limit):
            pass
        print(json.dumps({
            "rows_valid": stats.rows_valid,
            "duplicate_ids": stats.duplicate_ids,
            "missing_ids": stats.missing_ids,
            "missing_names": stats.missing_names,
            "zero_price_rows": stats.zero_price_rows,
            "available_false_rows": stats.available_false_rows,
            "unit_values_count": stats.unit_values_count,
            "repeated_param_rows": stats.repeated_param_rows,
        }, ensure_ascii=False, indent=2))
        return 0 if stats.record_errors == 0 else 1

    try:
        db_url = resolve_database_url(args.target)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    res = verify_live_db(csv_path, db_url, limit=args.limit)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    ok = (
        res["db_total_rows"] == args.expected_rows
        and res["db_unique_ids"] == args.expected_rows
        and res["db_missing_ids"] == 0
        and res["db_missing_names"] == 0
        and res["db_unit_values_count"] == res["csv_unit_values_count"]
        and res["db_repeated_param_rows"] == res["csv_repeated_param_rows"]
        and not res["sample_mismatches"]
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
