"""Read benchmark dataset JSON files."""
from __future__ import annotations

import json
from pathlib import Path

from .schema import BenchmarkDataset, BenchmarkDatasetError, parse_dataset


def load_dataset(path: Path) -> BenchmarkDataset:
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise BenchmarkDatasetError(f"Не удалось прочитать датасет {path}: {exc}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise BenchmarkDatasetError(f"Некорректный JSON датасета {path}: {exc}") from exc
    try:
        return parse_dataset(data)
    except BenchmarkDatasetError as exc:
        raise BenchmarkDatasetError(f"{path}: {exc}") from exc
