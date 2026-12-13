"""Measure packet format alone, using identical saved logical tasks.

Run from backend/: python scripts/benchmark_compact_requests.py PATH
Optional: --tokenizer /local/path/to/tokenizer.json (no downloads).
Only aggregate counters are printed. No requests or document text leave the machine.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.requirements.compact_payload import ID_PROMPT, POOL_PROMPT, compact_request


def request_parts(data):
    if not isinstance(data, dict):
        return None
    if isinstance(data.get("messages"), list):
        messages = {m.get("role"): m.get("content") for m in data["messages"]
                    if isinstance(m, dict)}
        system, user = messages.get("system"), messages.get("user")
    else:
        system, user = data.get("system_prompt"), data.get("user_prompt")
    if not isinstance(system, str) or not isinstance(user, str):
        return None
    try:
        payload = json.loads(user)
    except ValueError:
        return None
    if not isinstance(payload, dict) or ID_PROMPT.strip() in system:
        return None
    phase = payload.get("phase")
    if not ((phase == "matching" and "znp_atoms" in payload)
            or (phase in {"coverage", "targeted", "contradictions"} and "stage_jobs" in payload)
            or (phase == "source_recovery" and "targets" in payload)):
        return None
    return phase, system, user, payload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", type=Path)
    parser.add_argument("--tokenizer", type=Path, help="Local tokenizer.json")
    args = parser.parse_args()
    tokenizer = None
    if args.tokenizer:
        from tokenizers import Tokenizer
        tokenizer = Tokenizer.from_file(str(args.tokenizer))
    files = set()
    for path in args.paths:
        if path.is_file():
            files.add(path)
        elif path.is_dir():
            files.update(path.rglob("*-request.json"))
        else:
            parser.error(f"Path does not exist: {path}")
    if not files:
        parser.error("No request JSON files found")
    stats = defaultdict(lambda: {"packets": 0, "jobs": 0, "old_bytes": 0,
                                  "new_bytes": 0, "old_tokens": 0, "new_tokens": 0,
                                  "encode_ms": 0.0})
    skipped = 0
    for path in sorted(files):
        try:
            parts = request_parts(json.loads(path.read_text(encoding="utf-8-sig")))
        except (OSError, ValueError, UnicodeError):
            skipped += 1
            continue
        if not parts:
            skipped += 1
            continue
        phase, system, user, payload = parts
        started = perf_counter()
        if phase == "source_recovery":
            # Production recovery intentionally uses its own unchanged format.
            encoded, new_system = user, system
        else:
            encoded, _ = compact_request(payload, records=True)
            new_system = system + ID_PROMPT + POOL_PROMPT
        elapsed = (perf_counter() - started) * 1000
        row = stats[phase]
        row["packets"] += 1
        row["jobs"] += len(payload.get("stage_jobs", payload.get("znp_atoms", payload.get("targets", []))))
        row["old_bytes"] += len(system.encode("utf-8")) + len(user.encode("utf-8"))
        row["new_bytes"] += len(new_system.encode("utf-8")) + len(encoded.encode("utf-8"))
        row["encode_ms"] += elapsed
        if tokenizer is not None:
            row["old_tokens"] += sum(len(tokenizer.encode(t, add_special_tokens=False).ids)
                                     for t in (system, user))
            row["new_tokens"] += sum(len(tokenizer.encode(t, add_special_tokens=False).ids)
                                     for t in (new_system, encoded))
    if not stats:
        parser.error("No supported legacy grouped requests. Supply v1 saved requests, not v2 outputs.")
    for phase, row in stats.items():
        row["format_changed"] = phase != "source_recovery"
        row["bytes_delta_pct"] = round(100 * (row["new_bytes"] / row["old_bytes"] - 1), 2)
        row["encode_ms"] = round(row["encode_ms"], 2)
        if tokenizer is None:
            del row["old_tokens"], row["new_tokens"]
        else:
            row["tokens_delta_pct"] = round(100 * (row["new_tokens"] / max(row["old_tokens"], 1) - 1), 2)
    print(json.dumps({"mode": "same_jobs_same_packets", "stages": dict(stats),
                      "skipped_files": skipped, "deepseek_requests": 0,
                      "token_counts": "local_estimate" if tokenizer else "not_measured"},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
