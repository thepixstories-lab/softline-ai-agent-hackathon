import csv
import gzip
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from export_csv import ConversionError, convert_feed

XML = """<?xml version="1.0" encoding="UTF-8"?>
<yml_catalog>
  <shop>
    <categories>
      <category id="1">ПО</category>
      <category id="2" parentId="1">Системы и программы</category>
      <category id="3" parentId="2">Редакция «Бизнес»</category>
    </categories>
    <offers>
      <offer id="10" group_id="7" available="true">
        <name>Продукт «А»</name><vendor>Производитель</vendor>
        <price>0</price><currencyId>RUR</currencyId><categoryId>3</categoryId>
        <description>Первая строка
Вторая строка; с кавычкой "да"</description>
        <param name="Язык">Русский</param>
        <param name="Язык">Английский</param>
        <param name="Частота" unit="ГГц">2.7</param>
        <param name="Память" unit="ГБ">8 ГБ</param>
        <param name="Диск" unit="smart">1 ТБ</param>
        <param name="Пустое"></param>
        <param></param>
      </offer>
      <offer id="11" group_id="7" available="false">
        <name>Вариант 2</name><price>100</price><categoryId>3</categoryId>
        <param name="Частота" unit="МГц">2700</param>
      </offer>
      <offer id="11" available="true">
        <name>Дубликат ID</name><categoryId>999</categoryId>
        <unknownField>Дополнительные данные</unknownField>
        <param name="Язык">Русский | Английский</param>
      </offer>
      <offer available="false"><price>5</price><categoryId>3</categoryId></offer>
    </offers>
  </shop>
</yml_catalog>
""".encode("utf-8")


class MindboxCsvTests(unittest.TestCase):
    def convert(self, source: Path, output: Path, **kwargs):
        return convert_feed(source, output, **kwargs)

    def test_plain_xml_repeated_params_units_categories_and_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "feed.xml", root / "products.csv"
            source.write_bytes(XML)
            report = self.convert(source, output)
            with output.open(encoding="utf-8", newline="") as handle:
                rows = list(csv.DictReader(handle, delimiter=";"))
            self.assertEqual(len(rows), 4)
            self.assertEqual(report["summary"]["offers_parsed"], 4)
            self.assertEqual(report["summary"]["rows_written"], 4)
            self.assertEqual(report["summary"]["unique_ids"], 2)
            self.assertEqual(report["summary"]["duplicate_id_occurrences"], 1)
            self.assertEqual(report["summary"]["missing_ids"], 1)
            self.assertEqual(report["summary"]["missing_names"], 1)
            self.assertEqual(rows[0]["category_name"], "Редакция «Бизнес»")
            self.assertEqual(rows[0]["category_path"], "ПО > Системы и программы > Редакция «Бизнес»")
            mapping = report["parameter_statistics"]["column_mapping"]
            langs = json.loads(rows[0][mapping["Язык"]])
            self.assertEqual([x["value"] for x in langs], ["Русский", "Английский"])
            self.assertEqual(json.loads(rows[0][mapping["Частота"]]), [{"value": "2.7", "unit": "ГГц"}])
            self.assertEqual(json.loads(rows[0][mapping["Память"]]), [{"value": "8 ГБ", "unit": "ГБ"}])
            self.assertEqual(json.loads(rows[0][mapping["Диск"]]), [{"value": "1 ТБ", "unit": "smart"}])
            self.assertEqual(json.loads(rows[0][mapping["Пустое"]]), [{"value": ""}])
            self.assertTrue(rows[0]["description"].startswith("Первая строка\nВторая строка"))
            extra_col = report["schema"]["unknown_child_columns"]["unknownField"]
            self.assertEqual(rows[2][extra_col], "Дополнительные данные")
            self.assertEqual(rows[1]["available"], "false")
            self.assertEqual(rows[1]["price"], "100")
            self.assertEqual(report["summary"]["unnamed_param_values"], 1)

    def test_gzip_detected_by_magic_even_with_xml_extension(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "feed.xml", root / "products.csv"
            source.write_bytes(gzip.compress(XML))
            report = self.convert(source, output)
            self.assertEqual(report["metadata"]["detected_format"], "gzip")
            self.assertEqual(report["summary"]["rows_written"], 4)

    def test_rerun_overwrites_old_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "feed.xml", root / "products.csv"
            source.write_bytes(XML)
            output.write_text("OLD CONTENT", encoding="utf-8")
            self.convert(source, output)
            self.assertNotIn("OLD CONTENT", output.read_text(encoding="utf-8"))

    def test_malformed_xml_keeps_previous_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "broken.xml", root / "products.csv"
            source.write_text("<yml_catalog><shop><offers><offer></offers></shop></yml_catalog>", encoding="utf-8")
            output.write_text("PREVIOUS", encoding="utf-8")
            with self.assertRaises(ConversionError):
                self.convert(source, output)
            self.assertEqual(output.read_text(encoding="utf-8"), "PREVIOUS")

    def test_missing_category_is_reported_without_dropping_offer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "feed.xml", root / "products.csv"
            source.write_bytes(XML)
            report = self.convert(source, output)
            self.assertEqual(report["categories"]["offers_with_unknown_category_id"], 1)
            with output.open(encoding="utf-8", newline="") as handle:
                self.assertEqual(len(list(csv.DictReader(handle, delimiter=";"))), 4)

    def test_delimiter_and_encoding_are_configurable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, output = root / "feed.xml", root / "products.csv"
            source.write_bytes(XML)
            self.convert(source, output, delimiter=",", encoding="utf-8-sig")
            with output.open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle, delimiter=","))
            self.assertEqual(rows[0]["name"], "Продукт «А»")

    def test_input_and_output_cannot_be_same_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "same.xml"
            source.write_bytes(XML)
            with self.assertRaises(ConversionError):
                self.convert(source, source)


if __name__ == "__main__":
    unittest.main()
