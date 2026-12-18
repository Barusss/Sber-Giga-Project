"""Command line interface for offline benchmark runs."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys

from .loader import load_dataset
from .runner import run_dataset
from .schema import BenchmarkDatasetError


def _localize_parser_output(text: str) -> str:
    if text.startswith("usage: "):
        text = "использование: " + text[len("usage: "):]
    lines = text.splitlines(keepends=True)
    for index, line in enumerate(lines):
        stripped = line.rstrip("\r\n")
        if stripped in {"options:", "optional arguments:"}:
            lines[index] = "параметры:" + line[len(stripped):]
    return "".join(lines)


def _localize_parser_error(message: str) -> str:
    replacements = (
        ("the following arguments are required: ", "обязательные аргументы не указаны: "),
        ("unrecognized arguments: ", "нераспознанные аргументы: "),
        ("expected one argument", "ожидается одно значение"),
        ("expected at least one argument", "ожидается хотя бы одно значение"),
    )
    for source, target in replacements:
        message = message.replace(source, target)
    message = re.sub(r"^argument (--[\w-]+): ", r"аргумент \1: ", message)
    message = re.sub(r"^option (--[\w-]+): ", r"параметр \1: ", message)
    return message


class _RussianArgumentParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs["add_help"] = False
        super().__init__(*args, **kwargs)
        self._optionals.title = "параметры"
        self.add_argument(
            "-h",
            "--help",
            action="help",
            help="показать это сообщение и выйти",
        )

    def format_usage(self) -> str:
        return _localize_parser_output(super().format_usage())

    def format_help(self) -> str:
        return _localize_parser_output(super().format_help())

    def error(self, message: str) -> None:
        self.print_usage(sys.stderr)
        self.exit(2, f"ошибка: {_localize_parser_error(message)}\n")


def positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError("ожидается целое число >= 1") from None
    if parsed < 1:
        raise argparse.ArgumentTypeError("ожидается целое число >= 1")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = _RussianArgumentParser(
        description="Офлайн-бенчмарк native tool-calling сопоставления ЗнП и ТУ.",
    )
    parser.add_argument(
        "--dataset",
        type=Path,
        required=True,
        help="Путь к JSON-датасету бенчмарка.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Путь к JSON-файлу результата.",
    )
    parser.add_argument(
        "--latency-repeats",
        type=positive_int,
        default=5,
        help="Количество локальных повторов latency на кейс (по умолчанию 5).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        dataset = load_dataset(args.dataset)
    except BenchmarkDatasetError as exc:
        print(f"Ошибка датасета: {exc}", file=sys.stderr)
        return 2
    result = run_dataset(dataset, latency_repeats=args.latency_repeats)
    try:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps(result, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError as exc:
        print(f"Не удалось записать результат: {exc}", file=sys.stderr)
        return 1
    print(f"Результат сохранён: {args.out}")
    return 0
