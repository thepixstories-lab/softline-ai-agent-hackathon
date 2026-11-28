#!/usr/bin/env python3
"""Streaming Mindbox XML feed profiler.

The first development stage profiles the real feed before any CSV mapping is
implemented. The profiler uses only Python's standard library.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Iterator


class FeedInputError(Exception):
    """Raised when the input is not a supported XML or gzip XML file."""


def local_name(tag: str) -> str:
    """Return an XML local name, stripping an optional namespace."""
    if tag.startswith("{"):
        return tag.split("}", 1)[1]
    return tag


def normalize_path(value: str | None) -> tuple[str, ...] | None:
    if not value:
        return None
    parts = tuple(part for part in value.strip().strip("/").split("/") if part)
    return parts or None


@contextmanager
def open_xml_stream(path: Path) -> Iterator[tuple[BinaryIO, str]]:
    """Open plain XML or gzip XML based on its byte signature, not extension."""
    raw = path.open("rb")
    try:
        header = raw.read(8192)
        raw.seek(0)

        if header.startswith(b"\x1f\x8b"):
            stream = gzip.GzipFile(fileobj=raw, mode="rb")
            try:
                yield stream, "gzip"
            finally:
                stream.close()
            return

        if header.startswith(b"BZh"):
            raise FeedInputError("Обнаружен bzip2; этот формат пока не поддерживается.")
        if header.startswith(b"\xfd7zXZ\x00"):
            raise FeedInputError("Обнаружен xz; этот формат пока не поддерживается.")
        if header.startswith(b"PK\x03\x04"):
            raise FeedInputError("Обнаружен ZIP-архив; ожидается XML или gzip XML.")

        probe = header
        if probe.startswith(b"\xef\xbb\xbf"):
            probe = probe[3:]
        probe = probe.lstrip()
        if not probe.startswith(b"<") and not probe.startswith((b"\xff\xfe", b"\xfe\xff")):
            raise FeedInputError(
                "Сигнатура не соответствует XML или gzip XML. "
                "Проверьте исходный файл и его фактический формат."
            )

        yield raw, "xml"
    finally:
        raw.close()


class FeedProfiler:
    def __init__(
        self,
        *,
        record_path: tuple[str, ...] | None = None,
        id_attribute: str = "id",
        name_element: str = "name",
        sample_limit: int = 5,
        sample_chars: int = 180,
    ) -> None:
        self.record_path = record_path
        self.id_attribute = id_attribute
        self.name_element = name_element
        self.sample_limit = sample_limit
        self.sample_chars = sample_chars

        self.element_counts: Counter[str] = Counter()
        self.attribute_names: dict[str, Counter[str]] = defaultdict(Counter)
        self.attribute_samples: dict[str, dict[str, list[str]]] = defaultdict(
            lambda: defaultdict(list)
        )
        self.text_samples: dict[str, list[str]] = defaultdict(list)
        self.child_count_distribution: dict[str, dict[str, Counter[int]]] = defaultdict(
            lambda: defaultdict(Counter)
        )

        self.param_occurrences: Counter[str] = Counter()
        self.param_value_samples: dict[str, list[str]] = defaultdict(list)

        self.records_seen = 0
        self.unique_ids: set[str] = set()
        self.duplicate_id_occurrences = 0
        self.duplicate_id_samples: list[str] = []
        self.records_missing_id = 0
        self.records_missing_name = 0
        self.record_attribute_presence: Counter[str] = Counter()
        self.record_field_presence: Counter[str] = Counter()
        self.record_field_occurrences: Counter[str] = Counter()
        self.record_repeated_fields: Counter[str] = Counter()
        self.record_field_empty_occurrences: Counter[str] = Counter()
        self.record_field_empty_records: Counter[str] = Counter()
        self.record_param_presence: Counter[str] = Counter()
        self.record_param_occurrences: Counter[str] = Counter()
        self.record_param_repeated: Counter[str] = Counter()
        self.record_param_empty_occurrences: Counter[str] = Counter()
        self.record_name_samples: list[str] = []

        self.root_tag: str | None = None
        self.element_total = 0
        self.max_depth = 0
        self._active_record: dict | None = None

    def _add_sample(self, bucket: list[str], value: str) -> None:
        if len(bucket) < self.sample_limit:
            bucket.append(value[: self.sample_chars])

    def _finish_record(self) -> None:
        assert self._active_record is not None
        record = self._active_record
        self.records_seen += 1

        record_id = record.get("id")
        if not record_id:
            self.records_missing_id += 1
        elif record_id in self.unique_ids:
            self.duplicate_id_occurrences += 1
            self._add_sample(self.duplicate_id_samples, record_id)
        else:
            self.unique_ids.add(record_id)

        record_name = record.get("name")
        if not record_name:
            self.records_missing_name += 1
        else:
            self._add_sample(self.record_name_samples, record_name)

        for field, count in record["fields"].items():
            self.record_field_presence[field] += 1
            self.record_field_occurrences[field] += count
            if count > 1:
                self.record_repeated_fields[field] += 1

        for field, count in record["empty_fields"].items():
            self.record_field_empty_occurrences[field] += count
            self.record_field_empty_records[field] += 1

        for param_name, count in record["params"].items():
            self.record_param_presence[param_name] += 1
            self.record_param_occurrences[param_name] += count
            if count > 1:
                self.record_param_repeated[param_name] += 1
        for param_name, count in record["empty_params"].items():
            self.record_param_empty_occurrences[param_name] += count

        self._active_record = None

    def profile(self, path: Path) -> dict:
        started = time.perf_counter()
        source_size = path.stat().st_size
        frames: list[dict] = []
        xml_format = "unknown"

        try:
            with open_xml_stream(path) as (stream, xml_format):
                for event, element in ET.iterparse(stream, events=("start", "end")):
                    if event == "start":
                        tag = local_name(element.tag)
                        parent_path = frames[-1]["path"] if frames else ()
                        current_path = parent_path + (tag,)
                        path_key = "/" + "/".join(current_path)

                        if frames:
                            frames[-1]["children"][tag] += 1
                        else:
                            self.root_tag = tag

                        self.element_total += 1
                        self.max_depth = max(self.max_depth, len(current_path))
                        self.element_counts[path_key] += 1

                        for attr_name, attr_value in element.attrib.items():
                            self.attribute_names[path_key][attr_name] += 1
                            self._add_sample(
                                self.attribute_samples[path_key][attr_name], attr_value
                            )

                        if self.record_path and current_path == self.record_path:
                            if self._active_record is not None:
                                raise FeedInputError(
                                    "Обнаружена вложенная запись с тем же record-path; "
                                    "нужна отдельная настройка профилирования."
                                )
                            self._active_record = {
                                "id": element.attrib.get(self.id_attribute, "").strip(),
                                "name": "",
                                "fields": Counter(),
                                "empty_fields": Counter(),
                                "params": Counter(),
                                "empty_params": Counter(),
                            }
                            for attr_name in element.attrib:
                                self.record_attribute_presence[attr_name] += 1

                        elif (
                            self._active_record is not None
                            and self.record_path is not None
                            and len(current_path) == len(self.record_path) + 1
                            and current_path[: len(self.record_path)] == self.record_path
                        ):
                            self._active_record["fields"][tag] += 1
                            if tag == "param":
                                param_name = element.attrib.get("name", "").strip()
                                if param_name:
                                    self._active_record["params"][param_name] += 1
                                    self.param_occurrences[param_name] += 1

                        frames.append(
                            {"element": element, "path": current_path, "children": Counter()}
                        )
                        continue

                    frame = frames[-1]
                    current_path = frame["path"]
                    path_key = "/" + "/".join(current_path)
                    value = (element.text or "").strip()
                    if value:
                        self._add_sample(self.text_samples[path_key], value)

                    if self._active_record is not None and self.record_path is not None:
                        if (
                            len(current_path) == len(self.record_path) + 1
                            and current_path[: len(self.record_path)] == self.record_path
                        ):
                            tag = current_path[-1]
                            if tag == self.name_element and value:
                                self._active_record["name"] = value
                            elif tag == "param":
                                param_name = element.attrib.get("name", "").strip()
                                if param_name and value:
                                    self._add_sample(
                                        self.param_value_samples[param_name], value
                                    )
                                elif param_name:
                                    self._active_record["empty_params"][param_name] += 1
                            elif not value:
                                self._active_record["empty_fields"][tag] += 1
                        if current_path == self.record_path:
                            self._finish_record()

                    for child_tag, child_count in frame["children"].items():
                        self.child_count_distribution[path_key][child_tag][child_count] += 1

                    if len(frames) > 1:
                        frames[-2]["element"].remove(element)
                    frames.pop()
                    element.clear()

        except ET.ParseError as exc:
            raise FeedInputError(f"XML повреждён или не завершён: {exc}") from exc
        except (OSError, EOFError) as exc:
            raise FeedInputError(f"Ошибка чтения входного файла: {exc}") from exc

        if frames:
            raise FeedInputError("XML завершился до закрытия всех элементов.")
        if self.records_seen and self._active_record is not None:
            raise FeedInputError("Не удалось завершить обработку последней записи.")

        elapsed = time.perf_counter() - started
        candidate_paths = [
            {"path": key, "count": count}
            for key, count in self.element_counts.most_common(100)
            if count > 1
        ]

        child_shapes = {}
        for parent_path, children in self.child_count_distribution.items():
            child_shapes[parent_path] = {
                child_tag: {str(n): count for n, count in sorted(distribution.items())}
                for child_tag, distribution in sorted(children.items())
            }

        record_stats = None
        if self.record_path:
            record_stats = {
                "path": "/" + "/".join(self.record_path),
                "records_seen": self.records_seen,
                "unique_ids": len(self.unique_ids),
                "duplicate_id_occurrences": self.duplicate_id_occurrences,
                "duplicate_id_samples": self.duplicate_id_samples,
                "records_missing_id": self.records_missing_id,
                "records_missing_name": self.records_missing_name,
                "record_attribute_presence": dict(self.record_attribute_presence),
                "field_presence_by_record": dict(self.record_field_presence),
                "field_total_occurrences": dict(self.record_field_occurrences),
                "records_with_repeated_fields": dict(self.record_repeated_fields),
                "empty_field_occurrences": dict(self.record_field_empty_occurrences),
                "records_with_empty_field": dict(self.record_field_empty_records),
                "parameter_presence_by_record": dict(self.record_param_presence),
                "parameter_total_occurrences": dict(self.record_param_occurrences),
                "records_with_repeated_parameter": dict(self.record_param_repeated),
                "empty_parameter_value_occurrences": dict(self.record_param_empty_occurrences),
                "parameter_value_samples": dict(self.param_value_samples),
                "record_name_samples": self.record_name_samples,
            }

        return {
            "input": str(path),
            "source_size_bytes": source_size,
            "detected_format": xml_format,
            "root_tag": self.root_tag,
            "element_total": self.element_total,
            "max_depth": self.max_depth,
            "element_counts_by_path": dict(sorted(self.element_counts.items())),
            "repeated_element_candidates": candidate_paths,
            "attributes_by_path": {
                path_key: {
                    "names": dict(sorted(names.items())),
                    "samples": dict(self.attribute_samples[path_key]),
                }
                for path_key, names in sorted(self.attribute_names.items())
            },
            "text_samples_by_path": dict(self.text_samples),
            "child_count_distribution": child_shapes,
            "parameter_name_occurrences": dict(self.param_occurrences),
            "record_stats": record_stats,
            "elapsed_seconds": round(elapsed, 3),
        }


def write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", newline="\n", dir=path.parent,
            prefix=f".{path.name}.", suffix=".tmp", delete=False
        ) as handle:
            temp_name = handle.name
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    finally:
        if temp_name and os.path.exists(temp_name):
            os.unlink(temp_name)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Потоковый анализ структуры Mindbox XML перед проектированием CSV."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    inspect_parser = subparsers.add_parser(
        "inspect", help="Построить профиль XML без изменения исходного файла."
    )
    inspect_parser.add_argument("--input", required=True, type=Path, help="Путь к XML или gzip XML.")
    inspect_parser.add_argument("--report", required=True, type=Path, help="Куда сохранить JSON-отчёт.")
    inspect_parser.add_argument(
        "--record-path",
        help="Путь к повторяющейся записи, например yml_catalog/shop/offers/offer.",
    )
    inspect_parser.add_argument("--id-attribute", default="id", help="Атрибут ID записи (по умолчанию: id).")
    inspect_parser.add_argument("--name-element", default="name", help="Дочерний элемент названия (по умолчанию: name).")
    inspect_parser.add_argument("--sample-limit", type=int, default=5, help="Число примеров на поле (1–20).")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "inspect":
        if not args.input.is_file():
            parser.error(f"Входной файл не найден: {args.input}")
        if args.sample_limit < 1 or args.sample_limit > 20:
            parser.error("--sample-limit должен быть в диапазоне 1–20.")
        if args.input.resolve() == args.report.resolve():
            parser.error("Файл отчёта не может совпадать с исходным XML.")

        profiler = FeedProfiler(
            record_path=normalize_path(args.record_path),
            id_attribute=args.id_attribute,
            name_element=args.name_element,
            sample_limit=args.sample_limit,
        )
        try:
            report = profiler.profile(args.input)
            write_json_atomic(args.report, report)
        except (FeedInputError, OSError) as exc:
            print(f"ОШИБКА: {exc}", file=sys.stderr)
            return 2

        record_stats = report.get("record_stats") or {}
        print(f"Формат: {report['detected_format']}")
        print(f"Корневой элемент: {report['root_tag']}")
        print(f"Всего XML-элементов: {report['element_total']}")
        if record_stats:
            print(f"Обработано записей: {record_stats['records_seen']}")
            print(f"Уникальных ID: {record_stats['unique_ids']}")
            print(f"Повторных ID: {record_stats['duplicate_id_occurrences']}")
            print(f"Без ID: {record_stats['records_missing_id']}")
            print(f"Без названия: {record_stats['records_missing_name']}")
        print(f"Время: {report['elapsed_seconds']} сек.")
        print(f"Отчёт: {args.report}")
        return 0

    parser.error("Неизвестная команда.")
    return 2


if __name__ == "__main__":
    arguments = sys.argv[1:]
    if arguments and arguments[0] == "inspect":
        raise SystemExit(main())
    from export_csv import main as convert_main
    raise SystemExit(convert_main(arguments))
