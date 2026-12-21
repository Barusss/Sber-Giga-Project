"""Offline assessment of a saved comparison; no model calls."""
import argparse
import json
from pathlib import Path

from app.benchmarks.metrics import assisted_review_metrics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("result", type=Path)
    parser.add_argument("--reference", type=Path)
    args = parser.parse_args()
    saved = json.loads(args.result.read_text(encoding="utf-8"))
    reference = json.loads(args.reference.read_text(encoding="utf-8")) if args.reference else None
    print(json.dumps(assisted_review_metrics(saved.get("result", saved), reference), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
