"""Offline source/extraction benchmark. No API credentials or LLM calls.

Run with PYTHONPATH=. python scripts/benchmark_structural_sources.py --tu FILE
Repeat --tu/--znp for a corpus. Output contains hashes and aggregate counts,
not source text. Independent gold annotations are required for accuracy/recall.
"""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from app.requirements.atomization import atomize_fragments
from app.requirements.source_coverage import source_coverage_ledger
from app.requirements.source_recovery import source_candidates, local_recovery_roles
from scripts.diagnose_deepseek_pair import load_fragments


def evaluate(path, side):
    document_id, fragments = load_fragments(path, side)
    pdf = path.suffix.lower() == ".pdf"
    raw = path.read_bytes()
    atoms = atomize_fragments(document_id, fragments, pdf_data=raw if pdf else None,
                              unverified_pdf=pdf, merge_numbered_children=not (pdf and side == "tu"))
    ledger = source_coverage_ledger(fragments, atoms, side=side)
    candidates = source_candidates(fragments, ledger, side=side, layout_unverified=pdf)
    return {
        "side": side, "sha256": sha256(raw).hexdigest(),
        "fragments": len(fragments), "atoms": len(atoms),
        "max_atom_chars": max((len(a.text) for a in atoms), default=0),
        "preamble_atoms": sum(a.clause_number == "Преамбула" for a in atoms),
        "by_role": ledger["by_role"], "unclassified": ledger["unclassified_count"],
        "extraction_methods": dict(Counter(f.extraction_method or "unknown" for f in fragments)),
        "warnings": dict(Counter(w for a in atoms for w in set(a.warnings))),
        "local_recoverable": len(local_recovery_roles(candidates)),
        "paid_calls": 0, "accuracy_measured": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tu", type=Path, action="append", default=[])
    parser.add_argument("--znp", type=Path, action="append", default=[])
    args = parser.parse_args()
    if not args.tu and not args.znp:
        parser.error("Provide at least one source document")
    print(json.dumps([evaluate(path, side) for side, paths in
                      (("tu", args.tu), ("znp", args.znp)) for path in paths],
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
