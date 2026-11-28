#!/usr/bin/env python3
"""Streaming Mindbox XML to one CSV file for RoboVoice V3."""
from __future__ import annotations

import argparse
import codecs
import csv
import gzip
import hashlib
import json
import logging
import os
import re
import sys
import tempfile
import time
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Iterator

OFFER_PATH = ("yml_catalog", "shop", "offers", "offer")
CATEGORY_PATH = ("yml_catalog", "shop", "categories", "category")
BASE_COLUMNS = [
    "id", "group_id", "available", "name", "vendor", "vendorUrl",
    "vendorCode", "url", "price", "oldprice", "currencyId", "categoryId",
    "category_name", "category_path", "picture", "delivery", "pickup",
    "description", "sales_notes",
]
BASE_CHILD_FIELDS = {
    "name", "vendor", "vendorUrl", "vendorCode", "url", "price", "oldprice",
    "currencyId", "categoryId", "picture", "delivery", "pickup",
    "description", "sales_notes", "group_id",
}
KNOWN_OFFER_ATTRIBUTES = {"id", "group_id", "available"}


class ConversionError(Exception):
    """An input or conversion error that must not replace the previous CSV."""


def local_name(tag: str) -> str:
    return tag.split("}", 1)[-1] if tag.startswith("{") else tag


def element_text(element: ET.Element) -> str:
    return "".join(element.itertext()).strip()


def json_cell(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def stable_column(prefix: str, label: str) -> str:
    normalized = unicodedata.normalize("NFKC", label)
    slug = re.sub(r"[^\w]+", "_", normalized, flags=re.UNICODE).strip("_")
    slug = (slug or "unnamed")[:48]
    digest = hashlib.sha1(label.encode("utf-8")).hexdigest()[:10]
    return f"{prefix}{slug}__{digest}"


def parse_delimiter(value: str) -> str:
    aliases = {"semicolon": ";", "comma": ",", "tab": "\t", "pipe": "|", r"\t": "\t"}
    result = aliases.get(value.lower(), value)
    if len(result) != 1 or result in {'"', "\r", "\n"}:
        raise argparse.ArgumentTypeError("Разделитель должен быть одним символом: ';', ',' или tab.")
    return result


@contextmanager
def open_xml_stream(path: Path) -> Iterator[tuple[BinaryIO, str]]:
    """Detect plain XML or gzip by signature; never trust the extension."""
    raw = path.open("rb")
    try:
        signature = raw.read(8192)
        raw.seek(0)
        if signature.startswith(b"\x1f\x8b"):
            stream = gzip.GzipFile(fileobj=raw, mode="rb")
            try:
                yield stream, "gzip"
            finally:
                stream.close()
            return
        if signature.startswith(b"BZh"):
            raise ConversionError("Обнаружен bzip2; поддерживаются только XML и gzip XML.")
        if signature.startswith(b"\xfd7zXZ\x00"):
            raise ConversionError("Обнаружен xz; поддерживаются только XML и gzip XML.")
        if signature.startswith(b"PK\x03\x04"):
            raise ConversionError("Обнаружен ZIP; ожидается XML или gzip XML.")
        probe = signature[3:] if signature.startswith(b"\xef\xbb\xbf") else signature
        if not probe.lstrip().startswith(b"<") and not probe.startswith((b"\xff\xfe", b"\xfe\xff")):
            raise ConversionError("Сигнатура файла не похожа на XML или gzip XML.")
        yield raw, "xml"
    finally:
        raw.close()


def iter_targets(stream: BinaryIO, targets: set[tuple[str, ...]]) -> Iterator[tuple[tuple[str, ...], ET.Element]]:
    """Yield selected complete elements and clear unrelated XML to bound memory."""
    stack: list[tuple[str, ET.Element]] = []
    for event, element in ET.iterparse(stream, events=("start", "end")):
        if event == "start":
            stack.append((local_name(element.tag), element))
            continue
        path = tuple(tag for tag, _ in stack)
        if path in targets:
            yield path, element
            if len(stack) > 1:
                stack[-2][1].remove(element)
            element.clear()
        else:
            inside_target = any(
                len(path) > len(target) and path[:len(target)] == target
                for target in targets
            )
            if not inside_target:
                element.clear()
        stack.pop()


def scan_feed(path: Path) -> dict:
    """First pass: collect category lookup and dynamic column names."""
    categories: dict[str, dict[str, str]] = {}
    duplicate_categories: set[str] = set()
    param_names: set[str] = set()
    unknown_children: set[str] = set()
    unknown_attributes: set[str] = set()
    unnamed_params = offers = 0
    try:
        with open_xml_stream(path) as (stream, detected_format):
            for target, element in iter_targets(stream, {OFFER_PATH, CATEGORY_PATH}):
                if target == CATEGORY_PATH:
                    category_id = element.attrib.get("id", "").strip()
                    if category_id:
                        if category_id in categories:
                            duplicate_categories.add(category_id)
                        else:
                            categories[category_id] = {
                                "name": element_text(element),
                                "parent_id": element.attrib.get("parentId", "").strip(),
                            }
                else:
                    offers += 1
                    unknown_attributes.update(
                        key for key in element.attrib if key not in KNOWN_OFFER_ATTRIBUTES
                    )
                    for child in list(element):
                        tag = local_name(child.tag)
                        if tag == "param":
                            name = child.attrib.get("name", "").strip()
                            if name:
                                param_names.add(name)
                            else:
                                unnamed_params += 1
                        elif tag not in BASE_CHILD_FIELDS:
                            unknown_children.add(tag)
    except ET.ParseError as exc:
        raise ConversionError(f"XML повреждён или не завершён: {exc}") from exc
    except (OSError, EOFError) as exc:
        raise ConversionError(f"Ошибка чтения XML: {exc}") from exc

    if offers == 0:
        raise ConversionError("Не найдены записи /yml_catalog/shop/offers/offer.")

    category_paths: dict[str, str] = {}
    category_errors: dict[str, str] = {}
    for category_id in categories:
        current, seen, names, error = category_id, set(), [], None
        while current:
            if current in seen:
                error = "cycle"
                break
            seen.add(current)
            category = categories.get(current)
            if category is None:
                error = "missing_parent"
                break
            if category["name"]:
                names.append(category["name"])
            current = category["parent_id"]
        if error:
            category_errors[category_id] = error
        else:
            category_paths[category_id] = " > ".join(reversed(names))

    return {
        "format": detected_format,
        "offers": offers,
        "categories": categories,
        "category_paths": category_paths,
        "category_errors": category_errors,
        "duplicate_categories": sorted(duplicate_categories),
        "param_columns": {name: stable_column("param__", name) for name in sorted(param_names)},
        "unknown_child_columns": {name: stable_column("xml__", name) for name in sorted(unknown_children)},
        "unknown_attribute_columns": {name: stable_column("offer_attr__", name) for name in sorted(unknown_attributes)},
        "unnamed_params": unnamed_params,
    }


def param_item(element: ET.Element) -> dict:
    item = {"value": element_text(element)}
    if "unit" in element.attrib:
        item["unit"] = element.attrib["unit"]
    extra = {k: v for k, v in element.attrib.items() if k not in {"name", "unit"}}
    if extra:
        item["attributes"] = extra
    return item


def convert_feed(
    input_path: Path,
    output_path: Path,
    *,
    delimiter: str = ";",
    encoding: str = "utf-8",
    report_path: Path | None = None,
    logger: logging.Logger | None = None,
) -> dict:
    logger = logger or logging.getLogger("mindbox-converter")
    source = input_path.expanduser().resolve()
    output = output_path.expanduser().resolve()
    if source == output:
        raise ConversionError("Входной XML и выходной CSV не могут быть одним файлом.")
    if not source.is_file():
        raise ConversionError(f"Входной файл не найден: {source}")
    codecs.lookup(encoding)
    output.parent.mkdir(parents=True, exist_ok=True)
    report_file = report_path.expanduser().resolve() if report_path else output.with_suffix(".report.json")
    if report_file in {source, output}:
        raise ConversionError("Путь отчёта должен отличаться от XML и CSV.")
    report_file.parent.mkdir(parents=True, exist_ok=True)

    started = time.perf_counter()
    source_size = source.stat().st_size
    schema = scan_feed(source)
    columns = list(BASE_COLUMNS)
    columns += [schema["unknown_child_columns"][k] for k in sorted(schema["unknown_child_columns"])]
    columns += [schema["unknown_attribute_columns"][k] for k in sorted(schema["unknown_attribute_columns"])]
    if schema["unnamed_params"]:
        columns.append("param__unnamed")
    columns += [schema["param_columns"][k] for k in sorted(schema["param_columns"])]

    field_occurrences: Counter[str] = Counter()
    field_presence: Counter[str] = Counter()
    blank_counts: Counter[str] = Counter()
    param_occurrences: Counter[str] = Counter()
    param_presence: Counter[str] = Counter()
    param_repeated: Counter[str] = Counter()
    param_extra_values: Counter[str] = Counter()
    param_empty_values: Counter[str] = Counter()
    param_units: Counter[str] = Counter()
    seen_ids: set[str] = set()
    duplicate_ids: set[str] = set()
    duplicate_id_occurrences = missing_ids = missing_names = 0
    unnamed_param_values = offers_repeated_params = offers_without_group = 0
    offers_missing_category = offers_unknown_category = offers_invalid_category = 0
    group_mismatches = offers_written = 0
    csv_temp = report_temp = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding=encoding, newline="", dir=output.parent,
            prefix=f".{output.name}.", suffix=".tmp", delete=False,
        ) as csv_handle:
            csv_temp = csv_handle.name
            writer = csv.writer(
                csv_handle, delimiter=delimiter, quotechar='"',
                quoting=csv.QUOTE_MINIMAL, doublequote=True, lineterminator="\n",
            )
            writer.writerow(columns)
            try:
                with open_xml_stream(source) as (stream, detected_format):
                    if detected_format != schema["format"]:
                        raise ConversionError("Формат XML изменился между проходами.")
                    for _, offer in iter_targets(stream, {OFFER_PATH}):
                        offers_written += 1
                        row = {column: "" for column in columns}
                        row["id"] = offer.attrib.get("id", "")
                        row["available"] = offer.attrib.get("available", "")
                        attr_group = offer.attrib.get("group_id", "")
                        if not attr_group:
                            offers_without_group += 1

                        fields: dict[str, list[str]] = defaultdict(list)
                        params: dict[str, list[dict]] = defaultdict(list)
                        unnamed: list[dict] = []
                        unknown: dict[str, list[str]] = defaultdict(list)
                        for child in list(offer):
                            tag = local_name(child.tag)
                            value = element_text(child)
                            if tag == "param":
                                name = child.attrib.get("name", "").strip()
                                item = param_item(child)
                                if name:
                                    params[name].append(item)
                                    param_occurrences[name] += 1
                                    param_units[name] += int("unit" in child.attrib)
                                    param_empty_values[name] += int(not item["value"])
                                else:
                                    unnamed.append({"name": None, **item})
                                    unnamed_param_values += 1
                            elif tag in BASE_CHILD_FIELDS:
                                fields[tag].append(value)
                                field_occurrences[tag] += 1
                            else:
                                unknown[tag].append(value)
                                field_occurrences[tag] += 1

                        for attr_name, attr_value in offer.attrib.items():
                            if attr_name not in KNOWN_OFFER_ATTRIBUTES:
                                row[schema["unknown_attribute_columns"][attr_name]] = attr_value

                        for field in BASE_CHILD_FIELDS - {"group_id"}:
                            values = fields.get(field, [])
                            if values:
                                row[field] = values[0] if len(values) == 1 else json_cell(values)
                                field_presence[field] += 1

                        child_groups = fields.get("group_id", [])
                        if attr_group and child_groups:
                            if any(value != attr_group for value in child_groups):
                                group_mismatches += 1
                                row["group_id"] = json_cell({"attribute": attr_group, "element": child_groups})
                            else:
                                row["group_id"] = attr_group
                        elif attr_group:
                            row["group_id"] = attr_group
                        elif child_groups:
                            row["group_id"] = child_groups[0] if len(child_groups) == 1 else json_cell(child_groups)
                        if child_groups:
                            field_occurrences["group_id"] += len(child_groups)
                            field_presence["group_id"] += 1

                        for name, values in unknown.items():
                            row[schema["unknown_child_columns"][name]] = values[0] if len(values) == 1 else json_cell(values)

                        repeated_in_offer = False
                        for name, items in params.items():
                            row[schema["param_columns"][name]] = json_cell(items)
                            param_presence[name] += 1
                            if len(items) > 1:
                                param_repeated[name] += 1
                                param_extra_values[name] += len(items) - 1
                                repeated_in_offer = True
                        if repeated_in_offer:
                            offers_repeated_params += 1
                        if unnamed:
                            row["param__unnamed"] = json_cell(unnamed)

                        product_id = row["id"].strip()
                        if not product_id:
                            missing_ids += 1
                        elif product_id in seen_ids:
                            duplicate_id_occurrences += 1
                            duplicate_ids.add(product_id)
                        else:
                            seen_ids.add(product_id)
                        if not row["name"]:
                            missing_names += 1

                        category_id = row["categoryId"].strip()
                        if not category_id:
                            offers_missing_category += 1
                        elif category_id not in schema["categories"]:
                            offers_unknown_category += 1
                        elif category_id in schema["category_errors"]:
                            offers_invalid_category += 1
                        else:
                            row["category_name"] = schema["categories"][category_id]["name"]
                            row["category_path"] = schema["category_paths"].get(category_id, "")

                        for column in columns:
                            if row[column] == "":
                                blank_counts[column] += 1
                        writer.writerow([row[column] for column in columns])
            except ET.ParseError as exc:
                raise ConversionError(f"XML повреждён или не завершён: {exc}") from exc
            except (OSError, EOFError) as exc:
                raise ConversionError(f"Ошибка чтения XML: {exc}") from exc

            if offers_written != schema["offers"]:
                raise ConversionError(
                    f"Количество offer между проходами различается: {schema['offers']} и {offers_written}."
                )
            csv_handle.flush()
            os.fsync(csv_handle.fileno())

        elapsed = round(time.perf_counter() - started, 3)
        report = {
            "metadata": {
                "source_file": str(source),
                "source_size_bytes": source_size,
                "detected_format": schema["format"],
                "output_file": str(output),
                "csv_size_bytes": Path(csv_temp).stat().st_size,
                "report_file": str(report_file),
                "encoding": encoding,
                "delimiter": "\\t" if delimiter == "\t" else delimiter,
                "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "elapsed_seconds": elapsed,
            },
            "summary": {
                "offers_scanned": schema["offers"],
                "offers_parsed": offers_written,
                "rows_written": offers_written,
                "columns_written": len(columns),
                "unique_ids": len(seen_ids),
                "duplicate_id_occurrences": duplicate_id_occurrences,
                "duplicate_unique_ids": len(duplicate_ids),
                "duplicate_id_samples": sorted(duplicate_ids)[:20],
                "missing_ids": missing_ids,
                "missing_names": missing_names,
                "record_errors": 0,
                "offers_with_repeated_params": offers_repeated_params,
                "unnamed_param_values": unnamed_param_values,
                "offers_without_group_id": offers_without_group,
                "group_id_attribute_element_mismatches": group_mismatches,
            },
            "categories": {
                "category_count": len(schema["categories"]),
                "duplicate_category_ids": schema["duplicate_categories"],
                "categories_with_invalid_paths": len(schema["category_errors"]),
                "category_path_errors": schema["category_errors"],
                "offers_with_missing_category_id": offers_missing_category,
                "offers_with_unknown_category_id": offers_unknown_category,
                "offers_with_invalid_category_path": offers_invalid_category,
                "offers_with_valid_category_path": (
                    offers_written - offers_missing_category - offers_unknown_category - offers_invalid_category
                ),
            },
            "field_statistics": {
                "field_occurrences": dict(sorted(field_occurrences.items())),
                "offers_with_field": dict(sorted(field_presence.items())),
                "blank_cells_by_column": dict(sorted(blank_counts.items())),
            },
            "parameter_statistics": {
                "unique_parameter_names": len(schema["param_columns"]),
                "parameter_occurrences": dict(sorted(param_occurrences.items())),
                "offers_with_parameter": dict(sorted(param_presence.items())),
                "offers_with_repeated_parameter": dict(sorted(param_repeated.items())),
                "extra_occurrences_from_repeats": dict(sorted(param_extra_values.items())),
                "empty_parameter_values": dict(sorted(param_empty_values.items())),
                "parameter_values_with_unit": dict(sorted(param_units.items())),
                "unnamed_param_count_in_schema_scan": schema["unnamed_params"],
                "column_mapping": schema["param_columns"],
            },
            "schema": {
                "base_columns": BASE_COLUMNS,
                "unknown_child_columns": schema["unknown_child_columns"],
                "unknown_attribute_columns": schema["unknown_attribute_columns"],
                "all_columns": columns,
            },
        }

        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=report_file.parent,
            prefix=f".{report_file.name}.", suffix=".tmp", delete=False,
        ) as report_handle:
            report_temp = report_handle.name
            json.dump(report, report_handle, ensure_ascii=False, indent=2)
            report_handle.write("\n")
            report_handle.flush()
            os.fsync(report_handle.fileno())

        os.replace(csv_temp, output)
        csv_temp = None
        os.replace(report_temp, report_file)
        report_temp = None
        logger.info("Создан CSV: %s строк, %s колонок за %s сек.", offers_written, len(columns), elapsed)
        return report
    except Exception:
        for temporary in (csv_temp, report_temp):
            if temporary:
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass
        raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Потоковая конвертация Mindbox XML в один CSV.")
    parser.add_argument("--input", required=True, help="Исходный XML или gzip XML.")
    parser.add_argument("--output", required=True, help="Путь к единственному CSV каталога.")
    parser.add_argument("--report", help="Путь к JSON-отчёту качества.")
    parser.add_argument("--delimiter", type=parse_delimiter, default=";", help="';' (по умолчанию), ',' или tab.")
    parser.add_argument("--encoding", default="utf-8", help="Кодировка CSV (по умолчанию utf-8; для Excel: utf-8-sig).")
    parser.add_argument("--log-file", help="Дополнительный файл журнала.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logger = logging.getLogger("mindbox-converter")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(stream_handler)
    if args.log_file:
        file_handler = logging.FileHandler(args.log_file, encoding="utf-8")
        file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(file_handler)
    try:
        report = convert_feed(
            Path(args.input), Path(args.output), delimiter=args.delimiter,
            encoding=args.encoding, report_path=Path(args.report) if args.report else None,
            logger=logger,
        )
    except (ConversionError, OSError, LookupError) as exc:
        logger.error("%s", exc)
        return 1
    summary, meta = report["summary"], report["metadata"]
    print("\nИтоги конвертации:")
    print(f"  Формат: {meta['detected_format']}")
    print(f"  Товарных записей / строк CSV: {summary['offers_parsed']} / {summary['rows_written']}")
    print(f"  Колонок: {summary['columns_written']}")
    print(f"  Уникальных ID: {summary['unique_ids']}; дубликатов: {summary['duplicate_id_occurrences']}")
    print(f"  Без ID: {summary['missing_ids']}; без названия: {summary['missing_names']}")
    print(f"  Размер CSV: {meta['csv_size_bytes']:,} байт; время: {meta['elapsed_seconds']} сек.")
    print(f"  CSV: {meta['output_file']}")
    print(f"  Отчёт: {meta['report_file']}")
    return 0
