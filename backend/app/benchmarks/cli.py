"""Command line interface for offline benchmark runs."""
from __future__ import annotations

import argparse
from pathlib import Path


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
