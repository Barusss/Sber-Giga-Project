"""Schema constants and dataclasses for offline benchmark datasets."""
from __future__ import annotations

SCHEMA_VERSION = 1
CASE_KIND = "native_tool_matching"
RELATIONS = frozenset({"supports", "partial", "conflicts"})
LINK_MODES = frozenset({"exact", "subset"})


class BenchmarkDatasetError(ValueError):
    """Raised when a benchmark dataset or one of its cases is invalid."""
