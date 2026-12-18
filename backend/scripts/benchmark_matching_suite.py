"""Paired, private benchmark of grouped matching strategies. Dry-run by default.

No production changes, no DB writes, no automatic retries. Gold annotations never
enter model messages. A byte-based token reservation is conservative, not billing.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
from app.ai.deepseek import DeepSeekAPIError, DeepSeekClient, DeepSeekResponseError
from app.core.config import settings
from app.requirements.grouped_matching import CONFLICT_FIRST_PROMPT, split_reply, validate_part_checks
from app.requirements.compact_payload import POOL_PROMPT, compact_request
from app.requirements.matching_tools import MATCHING_TOOLS
from scripts.benchmark_compact_requests import request_parts
from scripts.benchmark_matching_tools import prompt_messages, run_tool_round, tool_metrics, wire
from scripts.smoke_one_compact_group import SUFFIX, prepare_packet, quote_ok, save

# (checklist, conflict-first, thinking, tool-final strategy)
VARIANTS = {
    "plain": (False, False, "disabled", None),
    "conflict-first": (False, True, "disabled", None),
    "checklist": (True, False, "disabled", None),
    "thinking": (False, True, "enabled", None),
    "tools-independent": (False, True, "disabled", "independent_json"),
    "tools-native": (False, True, "disabled", "native"),
    "tools-thinking": (False, True, "enabled", "native"),
    "tools-thinking-independent": (False, True, "enabled", "independent_json"),
    "unpooled": (False, True, "disabled", None),
}
DEFAULT_VARIANTS = [v for v in VARIANTS if v != "unpooled"]
RELATIONS = {"supports", "partial", "conflicts"}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def path_id(value):
    return (isinstance(value, str) and 1 <= len(value) <= 64
            and all(c.isascii() and (c.isalnum() or c in "_-") for c in value))


def validate_gold(payload, gold):
    """Check only source membership, not the human's engineering annotation."""
    if not isinstance(gold, list):
        raise ValueError("expected must be a list")
    atoms = {a["id"]: a for a in payload["znp_atoms"]}
    seen = set()
    for row in gold:
        if not isinstance(row, dict):
            raise ValueError("Invalid gold row")
        label = row.get("id")
        aid, rid = row.get("atom_id"), row.get("requirement_id")
        if not path_id(label) or label in seen:
            raise ValueError("Invalid/duplicate gold label")
        seen.add(label)
        atom = atoms.get(aid)
        if (atom is None or rid not in atom["candidate_ids"] + atom["context_candidate_ids"]
                or row.get("relation") not in RELATIONS):
            raise ValueError("Gold outside allowed packet scope")
        if (not quote_ok(payload, atom, row.get("znp_anchor"))
                or len(row["znp_anchor"]) > 600
                or not quote_ok(payload, payload["tu_candidates"][rid], row.get("tu_anchor"))):
            raise ValueError("Gold anchor is not a continuous source quote")


def load_cases(manifest, max_bytes):
    data = read_json(manifest)
    if not isinstance(data, dict) or not isinstance(data.get("cases"), list) or not data["cases"]:
        raise ValueError("Manifest must contain a nonempty cases list")
    cases, ids, hashes = [], set(), set()
    for entry in data["cases"]:
        label = entry["id"]
        if not path_id(label) or label.casefold() in ids:
            raise ValueError("Invalid/duplicate case ID")
        ids.add(label.casefold())
        path = (manifest.parent / entry["request"]).resolve()
        if path.stat().st_size > 5_000_000:
            raise ValueError("Saved request exceeds file size cap")
        raw = path.read_bytes()
        sha = digest(raw)
        if sha in hashes or entry.get("sha256") != sha:
            raise ValueError("Duplicate input or source SHA256 mismatch")
        hashes.add(sha)
        parts = request_parts(json.loads(raw.decode("utf-8-sig")))
        if parts is None or parts[0] != "matching":
            raise ValueError("Expected saved v1 grouped matching request")
        # No document-specific assumptions; keep exactly the same atom/TU pools.
        focus = prepare_packet(parts[3], entry["clause"], max_bytes, focused=True,
                               require_focus_controls=False)
        checklist = prepare_packet(parts[3], entry["clause"], max_bytes, focused=False,
                                   require_focus_controls=False)
        if focus is None or checklist is None:
            raise ValueError("Ineligible packet or size limit; no input is truncated")
        gold = entry.get("expected", [])
        validate_gold(focus["payload"], gold)
        if type(entry.get("exhaustive", False)) is not bool:
            raise ValueError("exhaustive must be boolean")
        cases.append({"id": label, "sha256": sha, "focus": focus, "checklist": checklist,
                      "gold": gold, "exhaustive": entry.get("exhaustive", False)})
    return cases


def variant_packet(case, variant):
    checklist, conflict, thinking, strategy = VARIANTS[variant]
    packet = dict(case["checklist" if checklist else "focus"])
    if not checklist and not conflict:
        packet["prompt"] = packet["prompt"].replace(CONFLICT_FIRST_PROMPT, "")
    if variant == "unpooled":
        packet["encoded"], packet["ids"] = compact_request(packet["payload"], records=False)
        packet["prompt"] = packet["prompt"].replace(POOL_PROMPT, "")
    return packet, thinking, strategy


def score(packet, answer, gold, *, exhaustive=False):
    """Recall of annotated findings; never infer semantic truth from exact quotes."""
    payload = packet["payload"]
    atoms = {a["id"]: a for a in payload["znp_atoms"]}
    replies = split_reply(answer, atoms)
    raw_rows = answer.get("links", []) if isinstance(answer, dict) else []
    if not isinstance(raw_rows, list):
        raw_rows = []
    candidate_hits, evidenced = set(), set()
    links = []
    checklist_counts = {k: 0 for k in ("linked", "not_found", "uncertain", "context", "unreviewed")}
    for aid, reply in replies.items():
        atom = atoms[aid]
        allowed = set(atom["candidate_ids"] + atom["context_candidate_ids"])
        exact_quotes = []
        for link in reply["links"]:
            if not isinstance(link, dict):
                links.append({"atom_id": aid, "allowed": False, "exact": False,
                              "gold_ids": [], "relation": None, "malformed": True})
                continue
            rid, relation = link.get("requirement_id"), link.get("relation")
            tq, zq = link.get("tu_quote"), link.get("znp_quote")
            permitted = isinstance(rid, str) and rid in allowed
            exact = (permitted and isinstance(relation, str) and relation in RELATIONS
                     and quote_ok(payload, atom, zq) and len(zq) <= 600
                     and quote_ok(payload, payload["tu_candidates"][rid], tq))
            if exact:
                exact_quotes.append({"quote": zq})
            matched = []
            for item in gold:
                if (aid, rid, relation) != (item["atom_id"], item["requirement_id"], item["relation"]):
                    continue
                candidate_hits.add(item["id"])
                if exact and item["tu_anchor"] in tq and item["znp_anchor"] in zq:
                    evidenced.add(item["id"])
                    matched.append(item["id"])
            links.append({"atom_id": aid, "requirement_id": rid, "relation": relation,
                          "tu_quote": tq, "znp_quote": zq, "reasoning": link.get("reasoning"),
                          "allowed": permitted, "exact": bool(exact), "gold_ids": matched})
        if atom.get("review_parts"):
            checks = validate_part_checks(payload["text_pool"][atom["text_id"]], reply, exact_quotes)
            if not checks:
                checklist_counts["unreviewed"] += len(atom["review_parts"])
            for check in checks:
                checklist_counts[check["status"]] += 1
    for aid in set(atoms) - set(replies):
        checklist_counts["unreviewed"] += len(atoms[aid].get("review_parts", []))
    unmatched = sum(not row["gold_ids"] for row in links)
    n = len(gold)
    raw_links = sum(len(row["links"]) for row in raw_rows if isinstance(row, dict)
                    and isinstance(row.get("links"), list))
    return {
        "atoms": len(atoms), "valid_rows": len(replies), "raw_rows": len(raw_rows),
        "missing_or_invalid_atom_ids": sorted(set(atoms) - set(replies)),
        "extra_or_invalid_rows": len(raw_rows) - len(replies),
        "search_more_rows": sum(row["search_more"] for row in replies.values()),
        "raw_proposed_links": raw_links, "ignored_links_in_invalid_rows": raw_links - len(links),
        "proposed_links": len(links), "allowed_links": sum(row["allowed"] for row in links),
        "exact_links": sum(row["exact"] for row in links),
        "gold_count": n, "candidate_relation_hits": len(candidate_hits), "evidenced": len(evidenced),
        "candidate_relation_recall": len(candidate_hits) / n if n else None,
        "evidence_recall": len(evidenced) / n if n else None,
        "missed_gold_ids": sorted({row["id"] for row in gold} - evidenced),
        "unmatched_links": unmatched,
        "exhaustive_gold_anchor_match_rate": (sum(bool(row["gold_ids"]) for row in links) / len(links)
                                              if exhaustive and links else None),
        "gold_by_relation": {relation: {
            "expected": sum(item["relation"] == relation for item in gold),
            "evidenced": sum(item["relation"] == relation and item["id"] in evidenced for item in gold),
        } for relation in sorted(RELATIONS)},
        "checklist_status_counts": checklist_counts,
        "exhaustive_gold": exhaustive, "review_links": links,
    }


def initial_body(packet, model, thinking, strategy, max_output):
    messages = (prompt_messages(packet) if strategy else [
        {"role": "system", "content": packet["prompt"].rstrip() + SUFFIX},
        {"role": "user", "content": packet["encoded"]}])
    body = {"model": model, "messages": messages, "thinking": {"type": thinking},
            "stream": False, "max_tokens": max_output}
    if thinking == "disabled":
        body["temperature"] = 0
    if strategy:
        body.update(tools=MATCHING_TOOLS, tool_choice="auto")
    else:
        body["response_format"] = {"type": "json_object"}
    return body


def reservation(body):
    # Not the provider tokenizer; deliberately conservative UTF-8 envelope.
    return len(wire(body).encode("utf-8")) + body["max_tokens"] + 1024


def make_plan(cases, variants, repeat, model, max_output, context, max_request_bytes,
              max_http, max_tokens):
    jobs = []
    for case in cases:
        for index in range(repeat):
            # Rotate order across repeats/cases to reduce systematic ordering bias.
            offset = (len(jobs) // len(variants) + index) % len(variants)
            order = variants[offset:] + variants[:offset]
            for variant in order:
                packet, thinking, strategy = variant_packet(case, variant)
                body = initial_body(packet, model, thinking, strategy, max_output)
                size = len(wire(body).encode("utf-8"))
                if size > max_request_bytes or reservation(body) > context:
                    raise ValueError("Initial request exceeds configured size/context guard")
                jobs.append({"case": case["id"], "variant": variant, "repeat": index + 1,
                             "source_sha256": case["sha256"],
                             "gold_sha256": digest(wire([case["gold"], case["exhaustive"]]).encode()),
                             "request_sha256": digest(wire(body).encode()),
                             "atoms": len(packet["payload"]["znp_atoms"]),
                             "gold_count": len(case["gold"]),
                             "initial_bytes": size, "initial_reservation": reservation(body),
                             "max_http": 2 if strategy else 1})
    plan = {"model": model, "max_output_tokens": max_output, "context_guard": context,
            "max_request_bytes": max_request_bytes, "max_http": max_http,
            "max_total_tokens": max_tokens, "jobs": jobs,
            "worst_http": sum(job["max_http"] for job in jobs),
            "initial_reservation_sum": sum(job["initial_reservation"] for job in jobs)}
    plan["approval_sha256"] = digest(wire(plan).encode())
    return plan


class BudgetHTTP:
    """Shared budget, exact request capture before send; no automatic continuation."""
    def __init__(self, http, plan):
        self.http, self.plan = http, plan
        self.attempts = self.tokens = 0
        self.halt = None
        self.directory = None
        self.local_attempts = 0
        self.usage = []

    def start_job(self, directory, job):
        self.job = job
        self.directory = directory
        self.local_attempts = 0
        self.usage = []

    def post(self, url, *, json, **kwargs):
        body = json
        reserve = reservation(body)
        if self.halt is None:
            if self.local_attempts == 0 and digest(wire(body).encode()) != self.job["request_sha256"]:
                self.halt = "plan_request_mismatch"
            elif self.local_attempts >= self.job["max_http"]:
                self.halt = "job_http_budget"
            elif self.attempts >= self.plan["max_http"]:
                self.halt = "http_budget"
            elif self.tokens + reserve > self.plan["max_total_tokens"]:
                self.halt = "token_reservation_budget"
            elif (len(wire(body).encode("utf-8")) > self.plan["max_request_bytes"]
                  or reserve > self.plan["context_guard"]):
                self.halt = "request_size_budget"
        if self.halt:
            raise DeepSeekAPIError("Benchmark stopped: " + self.halt)
        self.attempts += 1
        self.local_attempts += 1
        prefix = f"{self.local_attempts:02d}"
        save(self.directory / ("request-" + prefix + ".json"), body)
        try:
            response = self.http.post(url, json=body, **kwargs)
        except httpx.RequestError as exc:
            self.halt = "uncertain_transport"
            raise DeepSeekAPIError("Benchmark transport failure; no retry") from exc
        try:
            result = response.json()
        except ValueError:
            result = {"body": response.text}
        save(self.directory / ("response-" + prefix + ".json"),
             {"status": response.status_code, "body": result})
        usage = result.get("usage") if isinstance(result, dict) else None
        self.usage.append(usage)
        if isinstance(usage, dict) and type(usage.get("total_tokens")) is int and usage["total_tokens"] >= 0:
            self.tokens += usage["total_tokens"]
        else:
            self.halt = "unknown_usage"
        if response.status_code != 200:
            self.halt = "provider_http_error"
        if self.tokens > self.plan["max_total_tokens"]:
            self.halt = "reported_token_budget"
        return response


def run_job(case, job, plan, bounded, directory):
    packet, thinking, strategy = variant_packet(case, job["variant"])
    config = settings.model_copy(update={"deepseek_model": plan["model"],
                                         "deepseek_max_tokens": plan["max_output_tokens"],
                                         "deepseek_thinking": thinking,
                                         "deepseek_timeout_seconds": max(180, settings.deepseek_timeout_seconds)})
    directory.mkdir()
    bounded.start_job(directory, job)
    client = DeepSeekClient(config=config, http_client=bounded)
    trace = {}
    started = time.monotonic()
    try:
        if strategy:
            answer = run_tool_round(packet, client, context_bytes=plan["context_guard"],
                                    trace=trace, final_strategy=strategy)
        else:
            raw = client.complete(system_prompt=packet["prompt"], user_prompt=packet["encoded"], json_mode=True)
            answer = json.loads(raw)
            if not isinstance(answer, dict):
                raise DeepSeekResponseError("Benchmark answer not a JSON object")
            answer = packet["ids"].decode(answer)
        save(directory / "decoded_answer.json", answer)
        result = score(packet, answer, case["gold"], exhaustive=case["exhaustive"])
        result["status"] = "answered"
    except (DeepSeekAPIError, DeepSeekResponseError, ValueError, TypeError, KeyError) as exc:
        result = {"status": "failed", "error_type": type(exc).__name__}
    if strategy:
        save(directory / "trace.json", trace)
        result["tools"] = tool_metrics(packet, trace)
    result.update(job=job, http_attempts=bounded.local_attempts, usage=bounded.usage,
                  reported_tokens=sum(u["total_tokens"] for u in bounded.usage
                                      if isinstance(u, dict) and type(u.get("total_tokens")) is int),
                  seconds=round(time.monotonic() - started, 3), halt=bounded.halt)
    save(directory / "summary.json", result)
    return {k: v for k, v in result.items() if k != "review_links"}


def aggregate(plan, results):
    """Report all attempts and a paired subset; failures must not disappear."""
    variants = list(dict.fromkeys(job["variant"] for job in plan["jobs"]))
    answered_by_pair = {}
    for result in results:
        job = result["job"]
        if result["status"] == "answered":
            answered_by_pair.setdefault((job["case"], job["repeat"]), set()).add(job["variant"])
    common = {key for key, found in answered_by_pair.items() if found == set(variants)}

    def metrics(variant, paired=False):
        jobs = [job for job in plan["jobs"] if job["variant"] == variant and (
            not paired or (job["case"], job["repeat"]) in common)]
        rows = [r for r in results if r["job"]["variant"] == variant and (
            not paired or (r["job"]["case"], r["job"]["repeat"]) in common)]
        answered = [r for r in rows if r["status"] == "answered"]
        gold = sum(r["gold_count"] for r in answered)
        evidenced = sum(r["evidenced"] for r in answered)
        total_gold = sum(j["gold_count"] for j in jobs)
        total_links = sum(r["proposed_links"] for r in answered)
        exact_links = sum(r["exact_links"] for r in answered)
        usage = [u for r in rows for u in r["usage"] if isinstance(u, dict)]
        tool_rows = [r["tools"] for r in rows if "tools" in r]
        return {
            "planned": len(jobs), "answered": len(answered),
            "failed": len(rows) - len(answered), "not_run": len(jobs) - len(rows),
            "valid_atom_rows": sum(r["valid_rows"] for r in answered),
            "planned_atoms": sum(j["atoms"] for j in jobs),
            "expected_gold_in_answered": gold, "planned_gold": total_gold,
            "evidenced": evidenced, "evidence_recall_answered": evidenced / gold if gold else None,
            "evidence_coverage_planned": evidenced / total_gold if total_gold else None,
            "proposed_links": total_links, "exact_links": exact_links,
            "exact_link_rate": exact_links / total_links if total_links else None,
            "http_attempts": sum(r["http_attempts"] for r in rows),
            "reported_tokens": sum(r["reported_tokens"] for r in rows),
            "usage_complete": len(usage) == sum(r["http_attempts"] for r in rows) and
                all(type(u.get("total_tokens")) is int for u in usage),
            "usage_fields": {key: sum(u[key] for u in usage if type(u.get(key)) is int)
                             for key in ("prompt_tokens", "completion_tokens",
                                         "prompt_cache_hit_tokens", "prompt_cache_miss_tokens")
                             if any(type(u.get(key)) is int for u in usage)},
            "seconds": round(sum(r["seconds"] for r in rows), 3),
            "tool_jobs_with_calls": sum(t["requested"] > 0 for t in tool_rows),
            "tool_calls_requested": sum(t["requested"] for t in tool_rows),
            "tool_calls_successful": sum(t["successful"] for t in tool_rows),
        }
    return {
        "all_jobs": {v: metrics(v) for v in variants},
        "paired_cases": [{"case": case, "repeat": repeat} for case, repeat in sorted(common)],
        "paired_answered": {v: metrics(v, paired=True) for v in variants},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--variants", nargs="+", choices=tuple(VARIANTS), default=DEFAULT_VARIANTS)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--model", default=settings.deepseek_model)
    parser.add_argument("--max-output-tokens", type=int, default=6000)
    parser.add_argument("--max-packet-bytes", type=int, default=220000)
    parser.add_argument("--max-request-bytes", type=int, default=350000)
    parser.add_argument("--max-http", type=int, default=0)
    parser.add_argument("--max-total-tokens", type=int, default=0)
    parser.add_argument("--replay", action="append", default=[], metavar="CASE=DECODED_ANSWER_JSON",
                        help="Offline score of an already decoded answer; never calls provider")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--approve-plan")
    args = parser.parse_args()
    if (len(set(args.variants)) != len(args.variants) or not 1 <= args.repeat <= 5
            or min(args.max_packet_bytes, args.max_request_bytes, args.max_output_tokens) <= 0):
        parser.error("Invalid variants, repeat or budgets")
    cases = load_cases(args.manifest, args.max_packet_bytes)
    if args.replay:
        if args.execute:
            parser.error("--replay cannot be combined with --execute")
        by_id = {case["id"]: case for case in cases}
        reports = []
        for item in args.replay:
            label, sep, path = item.partition("=")
            if not sep or label not in by_id:
                parser.error("Replay requires a known CASE=DECODED_ANSWER_JSON")
            case = by_id[label]
            answer = read_json(Path(path))
            if not isinstance(answer, dict):
                parser.error("Replay expects a decoded JSON object")
            result = score(case["focus"], answer, case["gold"], exhaustive=case["exhaustive"])
            reports.append({"case": label, "answer_sha256": digest(Path(path).read_bytes()), **result})
        args.out.mkdir(parents=True, exist_ok=False)
        save(args.out / "replay.json", {"http_attempts": 0, "reports": reports})
        print(json.dumps({"http_attempts": 0, "reports": [
            {k: v for k, v in report.items() if k != "review_links"} for report in reports]},
            ensure_ascii=False, indent=2))
        return
    if min(args.max_http, args.max_total_tokens) <= 0:
        parser.error("Plan/execute requires positive --max-http and --max-total-tokens")
    plan = make_plan(cases, args.variants, args.repeat, args.model, args.max_output_tokens,
                     settings.requirements_grouped_context_tokens, args.max_request_bytes,
                     args.max_http, args.max_total_tokens)
    print(json.dumps({"plan": plan, "executing": args.execute}, ensure_ascii=False, indent=2), flush=True)
    if not args.execute:
        return
    if args.approve_plan != plan["approval_sha256"]:
        parser.error("Execution requires the exact dry-run plan hash")
    if plan["worst_http"] > args.max_http:
        parser.error("HTTP budget does not cover the planned worst case")
    if plan["initial_reservation_sum"] > args.max_total_tokens:
        parser.error("Token budget does not cover initial reservations")
    if not settings.deepseek_api_key.get_secret_value().strip():
        parser.error("DEEPSEEK_API_KEY is missing")
    args.out.mkdir(parents=True, exist_ok=False)
    save(args.out / "plan.json", plan)
    by_id = {case["id"]: case for case in cases}
    results = []
    with httpx.Client(transport=httpx.HTTPTransport(retries=0), follow_redirects=False) as http:
        bounded = BudgetHTTP(http, plan)
        for job in plan["jobs"]:
            if bounded.halt:
                break
            name = f'{job["case"]}--{job["variant"]}--{job["repeat"]:02d}'
            result = run_job(by_id[job["case"]], job, plan, bounded, args.out / name)
            results.append(result)
            print(json.dumps({"job": job, "status": result["status"],
                              "evidenced": result.get("evidenced"),
                              "reported_tokens": result["reported_tokens"],
                              "halt": bounded.halt}, ensure_ascii=False), flush=True)
        save(args.out / "summary.json", {"results": results, "planned": len(plan["jobs"]),
                                        "not_run": len(plan["jobs"]) - len(results),
                                        "http_attempts": bounded.attempts,
                                        "reported_tokens": bounded.tokens, "halt": bounded.halt,
                                        "comparison": aggregate(plan, results)})


if __name__ == "__main__":
    main()
