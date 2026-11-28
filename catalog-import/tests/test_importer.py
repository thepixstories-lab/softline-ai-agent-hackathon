import csv
import json
import tempfile
import unittest
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from import_products_to_supabase import ImportStats, build_param_key_map, iter_csv_records


REPO = Path(__file__).resolve().parents[2]


class TestSupabaseImporter(unittest.TestCase):
    def test_01_param_key_map_clean_and_collision_safe(self) -> None:
        cols = [
            "id",
            "param__Язык_интерфейса__d9396e7d7f",
            "param__Разрядность__09c9e2a0ac",
            "param__Тест__1111111111",
            "param__Тест__2222222222",
        ]
        m = build_param_key_map(cols)
        self.assertEqual(m["param__Язык_интерфейса__d9396e7d7f"], "Язык интерфейса")
        self.assertEqual(m["param__Разрядность__09c9e2a0ac"], "Разрядность")
        self.assertEqual(m["param__Тест__1111111111"], "Тест (1111111111)")
        self.assertEqual(m["param__Тест__2222222222"], "Тест (2222222222)")

    def test_02_preserves_repeated_params_order_units_zero_price_and_available_false(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "sample.csv"
            headers = [
                "id", "group_id", "available", "name", "vendor", "vendorUrl", "vendorCode",
                "url", "price", "oldprice", "currencyId", "categoryId", "category_name",
                "category_path", "picture", "delivery", "pickup", "description", "sales_notes",
                "param__Язык_интерфейса__d9396e7d7f", "param__Разрядность__09c9e2a0ac",
            ]
            row = [
                "504", "556", "false", "Adobe Test", "Adobe", "https://store.softline.ru/adobe/", "",
                "https://store.softline.ru/adobe/504/", "0.00", "", "RUR", "127", "Редакторы",
                "ПО > Редакторы", "https://img/1.png", "false", "false", "Описание", "",
                '[{"value":"Русская версия"},{"value":"Мультиязычный"}]',
                '[{"value":"32","unit":"bit"}]',
            ]
            with p.open("w", encoding="utf-8", newline="") as fh:
                w = csv.writer(fh, delimiter=";")
                w.writerow(headers)
                w.writerow(row)

            stats = ImportStats()
            recs = list(iter_csv_records(p, stats))
            self.assertEqual(len(recs), 1)
            self.assertEqual(stats.record_errors, 0)
            self.assertEqual(stats.zero_price_rows, 1)
            self.assertEqual(stats.available_false_rows, 1)
            self.assertEqual(stats.unit_values_count, 1)
            self.assertEqual(stats.repeated_param_rows, 1)
            params = json.loads(recs[0][-2])
            self.assertEqual(params["Язык интерфейса"], [{"value": "Русская версия"}, {"value": "Мультиязычный"}])
            self.assertEqual(params["Разрядность"], [{"value": "32", "unit": "bit"}])
            self.assertIn("32 bit", recs[0][-1])

    def test_03_duplicate_id_and_missing_name_caught(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "bad.csv"
            headers = [
                "id", "group_id", "available", "name", "vendor", "vendorUrl", "vendorCode",
                "url", "price", "oldprice", "currencyId", "categoryId", "category_name",
                "category_path", "picture", "delivery", "pickup", "description", "sales_notes",
            ]
            r1 = ["1", "", "true", "Товар 1", "V", "", "", "https://u/1", "100.00", "", "RUR", "1", "C", "A > C", "", "false", "false", "", ""]
            r2 = ["1", "", "true", "Товар Дубль", "V", "", "", "https://u/1", "100.00", "", "RUR", "1", "C", "A > C", "", "false", "false", "", ""]
            r3 = ["2", "", "true", "", "V", "", "", "https://u/2", "100.00", "", "RUR", "1", "C", "A > C", "", "false", "false", "", ""]
            with p.open("w", encoding="utf-8", newline="") as fh:
                w = csv.writer(fh, delimiter=";")
                w.writerow(headers)
                w.writerows([r1, r2, r3])

            stats = ImportStats()
            recs = list(iter_csv_records(p, stats))
            self.assertEqual(len(recs), 1)
            self.assertEqual(stats.duplicate_ids, 1)
            self.assertEqual(stats.missing_names, 1)
            self.assertEqual(stats.record_errors, 2)

    def test_04_sql_files_exist_and_are_idempotent(self) -> None:
        db_root = REPO / "database"
        schema = (db_root / "migrations" / "01_schema.sql").read_text(encoding="utf-8")
        funcs = (db_root / "functions" / "02_functions.sql").read_text(encoding="utf-8")
        perms = (db_root / "migrations" / "03_permissions.sql").read_text(encoding="utf-8")
        self.assertIn("CREATE TABLE IF NOT EXISTS public.products", schema)
        self.assertIn("CREATE INDEX IF NOT EXISTS idx_products_fts", schema)
        self.assertIn("CREATE FUNCTION public.search_products", funcs)
        self.assertIn("CREATE FUNCTION public.get_product_details", funcs)
        self.assertIn("robovoice_reader", perms)
        self.assertIn("GRANT SELECT ON public.products TO robovoice_reader", perms)


if __name__ == "__main__":
    unittest.main(verbosity=2)
