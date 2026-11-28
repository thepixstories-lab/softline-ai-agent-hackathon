#!/usr/bin/env python3
"""Streaming importer for Softline Mindbox CSV catalog -> Supabase PostgreSQL."""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterator

csv.field_size_limit(10**7)

PARAM_COL_RE = re.compile(r"^param__(.+)__([0-9a-f]{10})$")

STAGING_COLUMNS = (
    "id",
    "group_id",
    "available",
    "name",
    "vendor",
    "vendor_url",
    "vendor_code",
    "product_url",
    "price",
    "oldprice",
    "currency",
    "category_id",
    "category_name",
    "category_path",
    "picture",
    "delivery",
    "pickup",
    "description",
    "sales_notes",
    "params",
    "params_search_text",
)


def detect_connection_mode(database_url: str) -> str:
    lower = database_url.lower()
    if ":6543" in lower:
        return "transaction_pooler"
    if "pooler.supabase.com" in lower:
        return "session_pooler"
    return "direct"


def resolve_database_url(target: str = "debian") -> str:
    """Resolve connection string strictly by target so Debian imports never hit Supabase."""
    if target == "debian":
        url = os.environ.get("DEBIAN_DATABASE_URL", "").strip()
        if not url:
            raise RuntimeError(
                "DEBIAN_DATABASE_URL is not set. Set DEBIAN_DATABASE_URL in .env or environment."
            )
        lower = url.lower()
        if "supabase.co" in lower or "supabase.com" in lower:
            raise RuntimeError("Refusing to run Debian target against a Supabase URL.")
        return url
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError("DATABASE_URL is not set. Set DATABASE_URL in .env or environment.")
    return url


@dataclass
class ImportStats:
    rows_read: int = 0
    rows_valid: int = 0
    rows_loaded: int = 0
    rows_deleted: int = 0
    record_errors: int = 0
    duplicate_ids: int = 0
    missing_ids: int = 0
    missing_names: int = 0
    zero_price_rows: int = 0
    available_false_rows: int = 0
    available_true_rows: int = 0
    unit_values_count: int = 0
    repeated_param_rows: int = 0
    json_payload_bytes: int = 0
    core_payload_bytes: int = 0
    errors_sample: list[str] = field(default_factory=list)


def load_dotenv(env_path: Path) -> None:
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        os.environ.setdefault(key, val)


def build_param_key_map(fieldnames: list[str]) -> dict[str, str]:
    """Map CSV param__<name>__<hash> headers to clean human-readable keys without collisions."""
    raw_names: dict[str, str] = {}
    counts: dict[str, int] = {}
    for col in fieldnames:
        if not col.startswith("param__"):
            continue
        m = PARAM_COL_RE.match(col)
        human = m.group(1).replace("_", " ") if m else col[7:]
        raw_names[col] = human
        counts[human] = counts.get(human, 0) + 1

    key_map: dict[str, str] = {}
    for col, human in raw_names.items():
        if counts[human] == 1:
            key_map[col] = human
        else:
            m = PARAM_COL_RE.match(col)
            suffix = m.group(2) if m else col
            key_map[col] = f"{human} ({suffix})"
    return key_map


def parse_bool(val: str) -> bool:
    norm = (val or "").strip().lower()
    if norm in ("true", "1", "yes", "t"):
        return True
    if norm in ("false", "0", "no", "f", ""):
        return False
    raise ValueError(f"Invalid boolean value: {val!r}")


def parse_decimal(val: str, allow_none: bool = False) -> Decimal | None:
    s = (val or "").strip()
    if not s:
        if allow_none:
            return None
        return Decimal("0.00")
    try:
        dec = Decimal(s)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid decimal value: {val!r}") from exc
    if dec < 0:
        raise ValueError(f"Negative price not allowed: {val!r}")
    return dec


def transform_row(
    row: dict[str, str],
    param_key_map: dict[str, str],
    stats: ImportStats,
) -> tuple[Any, ...]:
    pid = (row.get("id") or "").strip()
    name = (row.get("name") or "").strip()
    if not pid:
        stats.missing_ids += 1
        raise ValueError("Missing product id")
    if not name:
        stats.missing_names += 1
        raise ValueError(f"Missing product name for id={pid}")

    available = parse_bool(row.get("available", ""))
    if available:
        stats.available_true_rows += 1
    else:
        stats.available_false_rows += 1

    price = parse_decimal(row.get("price", ""), allow_none=False)
    assert price is not None
    if price == 0:
        stats.zero_price_rows += 1
    oldprice = parse_decimal(row.get("oldprice", ""), allow_none=True)

    params_obj: dict[str, list[dict[str, Any]]] = {}
    search_tokens: list[str] = []
    has_repeated = False
    for col, clean_key in param_key_map.items():
        raw_val = (row.get(col) or "").strip()
        if not raw_val:
            continue
        parsed = json.loads(raw_val)
        if not isinstance(parsed, list):
            raise ValueError(f"Expected JSON list in {col} for id={pid}")
        if len(parsed) > 1:
            has_repeated = True
        vals_for_search: list[str] = []
        for item in parsed:
            if isinstance(item, dict):
                if item.get("unit") is not None:
                    stats.unit_values_count += 1
                v_str = str(item.get("value") or "").strip()
                u_str = str(item.get("unit") or "").strip()
                if v_str:
                    vals_for_search.append(f"{v_str} {u_str}".strip())
        if vals_for_search:
            search_tokens.append(f"{clean_key} {' '.join(vals_for_search)}")
        params_obj[clean_key] = parsed

    if has_repeated:
        stats.repeated_param_rows += 1

    params_json = json.dumps(params_obj, ensure_ascii=False, separators=(",", ":"))
    params_search_text = " | ".join(search_tokens)
    stats.json_payload_bytes += len(params_json.encode("utf-8"))

    record = (
        pid,
        (row.get("group_id") or "").strip() or None,
        available,
        name,
        (row.get("vendor") or "").strip() or None,
        (row.get("vendorUrl") or "").strip() or None,
        (row.get("vendorCode") or "").strip() or None,
        (row.get("url") or "").strip(),
        str(price),
        str(oldprice) if oldprice is not None else None,
        (row.get("currencyId") or "RUR").strip() or "RUR",
        (row.get("categoryId") or "").strip(),
        (row.get("category_name") or "").strip(),
        (row.get("category_path") or "").strip(),
        (row.get("picture") or "").strip() or None,
        parse_bool(row.get("delivery", "")),
        parse_bool(row.get("pickup", "")),
        (row.get("description") or "").strip() or None,
        (row.get("sales_notes") or "").strip() or None,
        params_json,
        params_search_text,
    )
    stats.core_payload_bytes += sum(len(str(x).encode("utf-8")) for x in record[:-2] if x is not None)
    return record


def iter_csv_records(
    csv_path: Path,
    stats: ImportStats,
    limit: int | None = None,
) -> Iterator[tuple[Any, ...]]:
    seen_ids: set[str] = set()
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh, delimiter=";")
        if not reader.fieldnames:
            raise ValueError("CSV file has no header")
        param_key_map = build_param_key_map(list(reader.fieldnames))
        for raw_row in reader:
            if limit is not None and stats.rows_read >= limit:
                break
            stats.rows_read += 1
            try:
                rec = transform_row(raw_row, param_key_map, stats)
                pid = rec[0]
                if pid in seen_ids:
                    stats.duplicate_ids += 1
                    raise ValueError(f"Duplicate id in CSV: {pid}")
                seen_ids.add(pid)
                stats.rows_valid += 1
                yield rec
            except Exception as exc:  # noqa: BLE001
                stats.record_errors += 1
                if len(stats.errors_sample) < 20:
                    stats.errors_sample.append(f"row={stats.rows_read}: {exc}")


def connect_pg(database_url: str):
    try:
        import psycopg  # type: ignore
        return psycopg.connect(database_url), "psycopg"
    except ImportError:
        try:
            import psycopg2  # type: ignore
            return psycopg2.connect(database_url), "psycopg2"
        except ImportError as exc:
            raise RuntimeError(
                "PostgreSQL driver not installed. Install with: pip install 'psycopg[binary]>=3.1'"
            ) from exc


def import_to_postgres(
    csv_path: Path,
    database_url: str,
    batch_size: int = 2000,
    min_rows: int = 1,
    prune_deleted: bool = False,
    limit: int | None = None,
) -> ImportStats:
    stats = ImportStats()
    conn_mode = detect_connection_mode(database_url)
    if conn_mode == "transaction_pooler":
        raise RuntimeError(
            "Transaction Pooler (:6543) is incompatible with multi-step COPY/staging imports. "
            "Use Supabase Session Pooler (:5432) or Direct Connection (:5432)."
        )
    conn, driver = connect_pg(database_url)
    run_id: int | None = None
    cols_sql = ", ".join(STAGING_COLUMNS)

    def tx():
        return conn.transaction() if driver == "psycopg" else conn

    try:
        with tx():
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO public.catalog_import_runs (status, source_file, connection_mode) VALUES (%s, %s, %s) RETURNING run_id",
                    ("running", str(csv_path.name), conn_mode),
                )
                run_id = cur.fetchone()[0]

        with tx():
            with conn.cursor() as cur:
                cur.execute("TRUNCATE TABLE public.products_staging")
                batch: list[tuple[Any, ...]] = []

                def flush_batch(rows_batch: list[tuple[Any, ...]]) -> None:
                    if not rows_batch:
                        return
                    if driver == "psycopg":
                        with cur.copy(f"COPY public.products_staging ({cols_sql}) FROM STDIN") as cp:
                            for r in rows_batch:
                                cp.write_row(r)
                    else:
                        import io
                        buf = io.StringIO()
                        writer = csv.writer(buf, delimiter="\t", quoting=csv.QUOTE_MINIMAL)
                        for r in rows_batch:
                            writer.writerow([r"\N" if v is None else v for v in r])
                        buf.seek(0)
                        cur.copy_from(buf, "products_staging", columns=STAGING_COLUMNS, sep="\t", null=r"\N")

                for rec in iter_csv_records(csv_path, stats, limit=limit):
                    batch.append(rec)
                    if len(batch) >= batch_size:
                        flush_batch(batch)
                        stats.rows_loaded += len(batch)
                        batch.clear()
                if batch:
                    flush_batch(batch)
                    stats.rows_loaded += len(batch)
                    batch.clear()

                if stats.record_errors > 0:
                    raise RuntimeError(f"Aborting swap due to {stats.record_errors} record errors")
                if stats.rows_loaded < min_rows:
                    raise RuntimeError(
                        f"Aborting swap: loaded {stats.rows_loaded} rows < min_rows={min_rows}"
                    )

                cur.execute("SELECT COUNT(*), COUNT(DISTINCT id) FROM public.products_staging")
                staged_cnt, distinct_cnt = cur.fetchone()
                if staged_cnt != distinct_cnt or staged_cnt != stats.rows_loaded:
                    raise RuntimeError(
                        f"Staging integrity mismatch: count={staged_cnt}, distinct={distinct_cnt}, loaded={stats.rows_loaded}"
                    )

                update_cols = [c for c in STAGING_COLUMNS if c != "id"]
                set_sql = ", ".join(f"{c} = EXCLUDED.{c}" for c in update_cols) + ", updated_at = NOW()"
                cur.execute(
                    f"""
                    INSERT INTO public.products ({cols_sql})
                    SELECT {cols_sql} FROM public.products_staging
                    ON CONFLICT (id) DO UPDATE SET {set_sql}
                    """
                )

                if prune_deleted:
                    cur.execute(
                        "DELETE FROM public.products p WHERE NOT EXISTS (SELECT 1 FROM public.products_staging s WHERE s.id = p.id)"
                    )
                    stats.rows_deleted = cur.rowcount

                cur.execute("TRUNCATE TABLE public.products_staging")

        with tx():
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE public.catalog_import_runs
                    SET finished_at = NOW(), status = 'success',
                        rows_read = %s, rows_loaded = %s, rows_upserted = %s, rows_deleted = %s,
                        unit_values_count = %s, repeated_param_rows = %s
                    WHERE run_id = %s
                    """,
                    (
                        stats.rows_read,
                        stats.rows_loaded,
                        stats.rows_loaded,
                        stats.rows_deleted,
                        stats.unit_values_count,
                        stats.repeated_param_rows,
                        run_id,
                    ),
                )
        return stats
    except Exception as exc:  # noqa: BLE001
        if run_id is not None:
            try:
                with tx():
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            UPDATE public.catalog_import_runs
                            SET finished_at = NOW(), status = 'failed',
                                rows_read = %s, rows_loaded = %s, error_message = %s
                            WHERE run_id = %s
                            """,
                            (stats.rows_read, stats.rows_loaded, str(exc)[:1000], run_id),
                        )
            except Exception:  # noqa: BLE001
                pass
        raise
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Import Softline Mindbox CSV to Supabase PostgreSQL")
    parser.add_argument("--csv", default=os.environ.get("CSV_PATH", "mindbox-converter/output/products.csv"))
    parser.add_argument("--target", choices=("debian", "supabase"), default="debian", help="Target DB env selector")
    parser.add_argument("--batch-size", type=int, default=int(os.environ.get("IMPORT_BATCH_SIZE", "2000")))
    parser.add_argument("--min-rows", type=int, default=1)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--prune-deleted", action="store_true")
    parser.add_argument("--dry-run", action="store_true", help="Stream & validate CSV without connecting to DB")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[1]
    load_dotenv(repo_root / ".env")
    csv_path = Path(args.csv)
    if not csv_path.is_absolute():
        csv_path = repo_root / csv_path
    if not csv_path.exists():
        print(f"CSV file not found: {csv_path}", file=sys.stderr)
        return 2

    t0 = time.monotonic()
    if args.dry_run:
        stats = ImportStats()
        for _ in iter_csv_records(csv_path, stats, limit=args.limit):
            pass
    else:
        try:
            db_url = resolve_database_url(args.target)
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        stats = import_to_postgres(
            csv_path=csv_path,
            database_url=db_url,
            batch_size=args.batch_size,
            min_rows=args.min_rows,
            prune_deleted=args.prune_deleted,
            limit=args.limit,
        )

    elapsed = round(time.monotonic() - t0, 2)
    report = {
        "mode": "dry_run" if args.dry_run else "postgres_import",
        "elapsed_seconds": elapsed,
        "rows_read": stats.rows_read,
        "rows_valid": stats.rows_valid,
        "rows_loaded": stats.rows_loaded,
        "rows_deleted": stats.rows_deleted,
        "record_errors": stats.record_errors,
        "duplicate_ids": stats.duplicate_ids,
        "missing_ids": stats.missing_ids,
        "missing_names": stats.missing_names,
        "zero_price_rows": stats.zero_price_rows,
        "available_false_rows": stats.available_false_rows,
        "available_true_rows": stats.available_true_rows,
        "unit_values_count": stats.unit_values_count,
        "repeated_param_rows": stats.repeated_param_rows,
        "core_payload_mb": round(stats.core_payload_bytes / (1024 * 1024), 2),
        "json_payload_mb": round(stats.json_payload_bytes / (1024 * 1024), 2),
        "errors_sample": stats.errors_sample,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if stats.record_errors == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
