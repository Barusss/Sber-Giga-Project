"""Command line interface for offline benchmark runs."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .loader import load_dataset
from .runner import run_dataset
from .schema import BenchmarkDatasetError


def positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError("ожидается целое число >= 1") from None
    if parsed < 1:
        raise argparse.ArgumentTypeError("ожидается целое число >= 1")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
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
