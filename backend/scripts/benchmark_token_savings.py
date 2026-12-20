"""Compare provider diagnostics from two completed runs of the same benchmark.

Run: python scripts/benchmark_token_savings.py before/events.jsonl after/events.jsonl
No provider requests. Only aggregates; no document text or identifiers are emitted.
"""
import argparse
import json
import math
from collections import defaultdict
from pathlib import Path


TOKEN_FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens",
                "prompt_cache_hit_tokens", "prompt_cache_miss_tokens")


def percentile(samples, p):
    if not samples:
        return None
    samples = sorted(samples)
    return samples[max(0, math.ceil(len(samples) * p) - 1)]


def summarize(events):
    calls = {}
    replay = defaultdict(int)
    for event in events:
        kind = event.get("event")
        phase = event.get("phase") or "unknown"
        if kind == "checkpoint.replay":
            replay[phase] += 1
        if not kind or not kind.startswith("provider.") or not event.get("call_id"):
            continue
        key = (event.get("run_id"), event["call_id"])
        call = calls.setdefault(key, {"phase": phase, "attempts": 0, "usage": None})
        if kind == "provider.request.start":
            call.update(phase=phase, request_bytes=event.get("request_bytes"))
        elif kind == "provider.http.attempt":
            call["attempts"] += 1
        elif kind == "provider.http.response":
            call.update(http_status=event.get("status_code"), latency=event.get("elapsed_ms"))
        elif kind == "provider.response.parsed":
            call["usage"] = event
        elif kind == "provider.response.accepted":
            call["accepted"] = True
        elif kind == "provider.response.rejected":
            call["accepted"] = False

    def aggregate(rows, replays):
        latency = [r["latency"] for r in rows if isinstance(r.get("latency"), (int, float))]
        result = {
            "logical_requests": len(rows),
            "http_attempts": sum(r["attempts"] for r in rows),
            "accepted": sum(r.get("accepted") is True for r in rows),
            "checkpoint_replays": replays,
            "usage_reported_requests": sum(r["usage"] is not None for r in rows),
            "latency_samples": len(latency),
            "latency_p50_ms": percentile(latency, .50),
            "latency_p95_ms": percentile(latency, .95),
        }
        for field in TOKEN_FIELDS:
            values = [(r["usage"] or {}).get(field) for r in rows]
            known = [v for v in values if type(v) is int and v >= 0]
            result[field] = sum(known) if len(known) == len(rows) else None
            result[field + "_reported"] = sum(known)
        return result

    by_phase = defaultdict(list)
    for call in calls.values():
        by_phase[call["phase"]].append(call)
    return {"total": aggregate(list(calls.values()), sum(replay.values())),
            "phases": {phase: aggregate(by_phase[phase], replay[phase])
                       for phase in sorted(set(by_phase) | set(replay))}}


def compare(before, after):
    left, right = summarize(before), summarize(after)
    fields = ("logical_requests", "http_attempts", *TOKEN_FIELDS,
              "latency_p50_ms", "latency_p95_ms")
    def delta(a, b):
        return {k: round(100 * (b[k] - a[k]) / a[k], 2)
                if a and b and a[k] is not None and b[k] is not None and a[k] > 0
                else None for k in fields}
    return {"before": left, "after": right,
            "delta_pct": {"total": delta(left["total"], right["total"]),
                          "phases": {p: delta(left["phases"].get(p), right["phases"].get(p))
                                     for p in sorted(set(left["phases"]) | set(right["phases"]))}},
            "quality": "Compare task success and grounded evidence using the same benchmark corpus separately.",
            "deepseek_requests_by_this_script": 0}


def read_events(path):
    with path.open(encoding="utf-8-sig") as file:
        return [json.loads(line) for line in file if line.strip()]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    args = parser.parse_args()
    before, after = read_events(args.before), read_events(args.after)
    if not before or not after:
        parser.error("Both event logs must be nonempty.")
    print(json.dumps(compare(before, after), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
