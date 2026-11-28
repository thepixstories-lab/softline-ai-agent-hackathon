import gzip
import tempfile
import unittest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from convert import FeedInputError, FeedProfiler, normalize_path


SAMPLE_XML = '''<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE yml_catalog SYSTEM "shops.dtd">
<yml_catalog date="2026-11-25 14:12">
  <shop>
    <currencies><currency id="RUR" rate="1" /></currencies>
    <categories><category id="1">ПО</category></categories>
    <offers>
      <offer id="101" group_id="10" available="true">
        <name>Продукт «А»</name><price>100.00</price><currencyId>RUR</currencyId>
        <description>Строка 1\nСтрока 2 &amp; символы</description>
        <param name="Версия">1.0</param><param name="Язык">Русский</param>
        <param name="Язык">Английский</param>
      </offer>
      <offer id="101" group_id="10" available="false">
        <name>Продукт «Б»</name><vendorCode></vendorCode><price>0.00</price>
        <param name="Версия">2.0</param><param name="Пустой атрибут"></param>
      </offer>
      <offer id="103" group_id="11" available="true">
        <price>50.00</price><param name="Тип лицензии">Подписка</param>
      </offer>
    </offers>
  </shop>
</yml_catalog>
'''.encode("utf-8")


class FeedProfilerTests(unittest.TestCase):
    def test_plain_xml_profile_and_record_statistics(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "feed.xml"
            source.write_bytes(SAMPLE_XML)
            profiler = FeedProfiler(
                record_path=normalize_path("yml_catalog/shop/offers/offer")
            )
            report = profiler.profile(source)

        self.assertEqual(report["detected_format"], "xml")
        self.assertEqual(report["root_tag"], "yml_catalog")
        stats = report["record_stats"]
        self.assertEqual(stats["records_seen"], 3)
        self.assertEqual(stats["unique_ids"], 2)
        self.assertEqual(stats["duplicate_id_occurrences"], 1)
        self.assertEqual(stats["records_missing_id"], 0)
        self.assertEqual(stats["records_missing_name"], 1)
        self.assertEqual(stats["records_with_repeated_parameter"]["Язык"], 1)
        self.assertEqual(stats["parameter_total_occurrences"]["Язык"], 2)
        self.assertEqual(stats["empty_field_occurrences"]["vendorCode"], 1)
        self.assertEqual(stats["empty_parameter_value_occurrences"]["Пустой атрибут"], 1)

    def test_gzip_is_detected_by_signature_not_extension(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "feed.xml"
            source.write_bytes(gzip.compress(SAMPLE_XML))
            report = FeedProfiler().profile(source)
        self.assertEqual(report["detected_format"], "gzip")
        self.assertEqual(report["root_tag"], "yml_catalog")

    def test_malformed_xml_raises_clear_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "broken.xml"
            source.write_text("<root><item></root>", encoding="utf-8")
            with self.assertRaisesRegex(FeedInputError, "XML повреждён"):
                FeedProfiler().profile(source)

    def test_unknown_binary_format_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "unknown.bin"
            source.write_bytes(b"\x00\x01\x02\x03not xml")
            with self.assertRaisesRegex(FeedInputError, "Сигнатура"):
                FeedProfiler().profile(source)

    def test_zip_is_not_mistaken_for_xml(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "feed.xml"
            source.write_bytes(b"PK\x03\x04fake")
            with self.assertRaisesRegex(FeedInputError, "ZIP-архив"):
                FeedProfiler().profile(source)


if __name__ == "__main__":
    unittest.main()