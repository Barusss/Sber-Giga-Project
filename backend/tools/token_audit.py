"""Offline TU/ZnP prompt audit. No paid calls, no production writes, no raw text in output."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from threading import Lock
from time import perf_counter
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from pydantic import SecretStr

from app.core.config import settings
from app.core.db import Base, SessionLocal
from app.core import models as m
from app.requirements import analysis as comparison_analysis
from app.requirements.analysis import analyze_project_requirements
from app.requirements.schemas import AnalyzeProjectRequirementsRequest
from app.requirements.znp_first import ZnPFirstAgent
from app.requirements.llm_tracking import TrackedRequirementsLLM
from app.requirements.checkpoints import estimate_reservation, request_fingerprint
from app.documents.parser import extract_blocks

JSON_SUFFIX = "\nReturn exactly one valid JSON object. Do not use Markdown fences."
SOURCE_DICTIONARY_INSTRUCTION = "\nВ массиве sources, source_fragments или context_sources объект с единственным ключом $source — точная ссылка на полную запись в source_dictionary. Используй её как исходную запись со всеми полями. Порядок ссылок и исходные ID сохраняются; в ответе используй прежние идентификаторы и дословные цитаты."
SOURCE_LIST_KEYS = frozenset(("sources", "source_fragments", "context_sources"))


class NetworkForbidden(BaseException):
    pass


def forbid_network(*args, **kwargs):
    raise NetworkForbidden("External network attempted during offline audit")


def dump(value):
    return json.dumps(value, ensure_ascii=False)


def compact_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def dictionary_candidate(payload):
    """Experimental matching payload; round-trip preserves every JSON value.

    Only exactly identical complete source records are shared. Do not merge
    by text alone, reorder source lists or alter engineering content.
    Returns None if there are no repeated records or reserved keys collide.
    This is used only for offline token measurements, never for a live call.
    """
    if not isinstance(payload, dict) or "source_dictionary" in payload:
        return None
    counts = Counter()
    collision = False

    def scan(value, source_list=False):
        nonlocal collision
        if isinstance(value, dict):
            if "$source" in value or "source_dictionary" in value:
                collision = True
            if source_list and isinstance(value.get("fragment_id"), str) and isinstance(value.get("text"), str):
                counts[compact_json(value)] += 1
            for key, child in value.items():
                scan(child, key in SOURCE_LIST_KEYS)
        elif isinstance(value, list):
            for item in value:
                scan(item, source_list)
    scan(payload)
    if collision:
        return None
    repeated = {record: str(index) for index, record in enumerate(
        (record for record, n in counts.items() if n > 1), 1)}
    if not repeated:
        return None

    def replace(value, source_list=False):
        if isinstance(value, dict):
            if source_list:
                key = compact_json(value)
                if key in repeated:
                    return {"$source": repeated[key]}
            return {key: replace(child, key in SOURCE_LIST_KEYS)
                    for key, child in value.items()}
        if isinstance(value, list):
            return [replace(item, source_list) for item in value]
        return value

    result = replace(payload)
    result["source_dictionary"] = {key: json.loads(record)
                                   for record, key in repeated.items()}
    return result


def decode_dictionary_candidate(payload):
    dictionary = payload["source_dictionary"]

    def expand(value, source_list=False):
        if isinstance(value, dict):
            if source_list and set(value) == {"$source"}:
                return dictionary[value["$source"]]
            return {key: expand(child, key in SOURCE_LIST_KEYS)
                    for key, child in value.items()}
        if isinstance(value, list):
            return [expand(item, source_list) for item in value]
        return value

    return expand({k: v for k, v in payload.items() if k != "source_dictionary"})


def first_quote(item):
    for source in item.get("source_fragments", []):
        quote = source.get("text", "").strip()
        if quote and quote in item.get("text", "") and len(quote) <= 1200:
            return quote
    return None


def fake_reply(phase, payload, scenario):
    if phase == "source_recovery":
        return {"fragment_id": payload["fragment_id"],
                "role": "technical" if scenario == "expanded" else "metadata"}
    if phase == "atomization":
        return {"atoms": []}
    if phase == "matching":
        links = []
        if scenario == "expanded":
            atom = payload["znp_atom"]
            zq = first_quote(atom)
            for candidate in payload["tu_candidates"]:
                tq = first_quote(candidate)
                # Only propose identical literal source quotes, not arbitrary
                # synthetic supports that can trigger the rejection guard.
                if tq and zq and tq == zq:
                    links.append({"requirement_id": candidate["requirement_id"],
                                  "relation": "supports", "tu_quote": tq,
                                  "znp_quote": zq, "confidence": 0.9,
                                  "reasoning": "offline exact-text probe"})
                    break
        return {"links": links, "search_more": scenario == "expanded" and not links}
    if phase == "targeted":
        return {"links": []}
    if phase == "coverage":
        return {"covered": scenario == "expanded",
                "object_consistent": scenario == "expanded",
                "evidence_ids": [e["link_id"] for e in payload["evidence"]]
                if scenario == "expanded" else [], "reasoning": "offline probe"}
    if phase == "contradictions":
        return {"conflicts": [], "uncertain_ids": []}
    raise NetworkForbidden("Unexpected LLM phase: " + phase)


def matching_source_profile(payload, count):
    """Measure literal repetition without removing any text or source association.

    Standalone JSON-string token counts are attribution metrics, not savings.
    Distinct fragment IDs with identical text remain distinct sources.
    """
    texts = Counter()
    sources = Counter()
    collection_tokens = Counter()
    collection_counts = Counter()
    def visit(value, path=""):
        if isinstance(value, dict):
            fragment = value.get("fragment_id")
            literal = value.get("text")
            if isinstance(fragment, str) and isinstance(literal, str) and literal:
                sources[(fragment, literal)] += 1
            if isinstance(literal, str) and literal:
                texts[literal] += 1
            for key, child in value.items():
                child_path = path + "." + key if path else key
                if key in ("context_sources", "source_fragments", "sources") and isinstance(child, list):
                    collection_tokens[child_path] += count(dump(child))
                    collection_counts[child_path] += len(child)
                visit(child, child_path)
        elif isinstance(value, list):
            for item in value:
                visit(item, path)
    visit(payload)
    result = Counter({
        "matching_text_occurrences": sum(texts.values()),
        "matching_distinct_text_per_request": len(texts),
        "matching_repeated_text_occurrences": sum(n - 1 for n in texts.values()),
        "matching_repeated_text_attribution_tokens": sum(
            (n - 1) * count(dump(value)) for value, n in texts.items() if n > 1),
        "matching_source_occurrences": sum(sources.values()),
        "matching_distinct_source_text_per_request": len(sources),
        "matching_repeated_source_text_occurrences": sum(n - 1 for n in sources.values()),
        "matching_repeated_source_text_attribution_tokens": sum(
            (n - 1) * count(dump(value)) for (_, value), n in sources.items() if n > 1),
    })
    for path, tokens in collection_tokens.items():
        result["matching_collection_tokens:" + path] = tokens
        result["matching_collection_entries:" + path] = collection_counts[path]
    return result


class AuditModel:
    def __init__(self, count, scenario):
        self.count = count
        self.scenario = scenario
        self.rows = defaultdict(Counter)
        self.seen = set()
        self.lock = Lock()

    def complete_json(self, *, system_prompt, user_prompt):
        phase = TrackedRequirementsLLM.phase(user_prompt)
        payload = json.loads(user_prompt)
        reply = fake_reply(phase, payload, self.scenario)
        system = system_prompt.rstrip() + JSON_SUFFIX
        system_tokens = self.count(system)
        user_tokens = self.count(user_prompt)
        # Standalone field counts are attribution estimates, not additive
        # exact counts (token boundaries can change).
        fields = {key: self.count(dump({key: value}))
                  for key, value in payload.items()}
        profile = matching_source_profile(payload, self.count) if phase == "matching" else {}
        compact = compact_json(payload)
        if json.loads(compact) != payload:
            raise AssertionError("Compact JSON changed payload values")
        compact_tokens = self.count(compact)
        candidate = dictionary_candidate(payload) if phase == "matching" else None
        dictionary_delta = 0
        if candidate is not None:
            encoded = compact_json(candidate)
            # Verify serialized round-trip including associations and list order.
            if decode_dictionary_candidate(json.loads(encoded)) != payload:
                raise AssertionError("Source dictionary changed original payload")
            # Include the additional instruction in the system prompt, count
            # the full resulting prompt, and compare with compact JSON.
            dictionary_tokens = self.count(system_prompt.rstrip() +
                                           SOURCE_DICTIONARY_INSTRUCTION + JSON_SUFFIX) + self.count(encoded)
            dictionary_delta = system_tokens + compact_tokens - dictionary_tokens
        fingerprint = request_fingerprint(system_prompt, user_prompt)
        with self.lock:
            row = self.rows[phase]
            row["calls"] += 1
            row.update(profile)
            row["system_tokens"] += system_tokens
            row["user_tokens"] += user_tokens
            row["input_text_tokens"] += system_tokens + user_tokens
            row["input_with_100_overhead_estimate"] += system_tokens + user_tokens + 100
            row["stub_output_tokens"] += self.count(dump(reply))
            row["output_cap_tokens"] += settings.deepseek_max_tokens
            row["reservation_estimate"] += estimate_reservation(system_prompt, user_prompt)
            row["max_input_text_tokens"] = max(row["max_input_text_tokens"],
                                               system_tokens + user_tokens)
            row["exact_duplicate_calls"] += int(fingerprint in self.seen)
            self.seen.add(fingerprint)
            for key, value in fields.items():
                row["field:" + key] += value
            row["compact_json_token_delta"] += user_tokens - compact_tokens
            if candidate is not None:
                row["dictionary_roundtrip_calls"] += 1
                row["dictionary_distinct_shared_records"] += len(candidate["source_dictionary"])
                row["dictionary_delta_vs_compact_tokens"] += dictionary_delta
                row["dictionary_if_smaller_delta_tokens"] += max(0, dictionary_delta)
        return reply


def copy_project(pair_id):
    """Read only from configured DB; all application writes go to private RAM SQLite."""
    target = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(target)
    with SessionLocal() as source, Session(target) as dest:
        if source.get_bind().dialect.name == "postgresql":
            source.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        pair = source.get(m.ComparisonPair, pair_id)
        if pair is None:
            raise ValueError("Comparison pair not found")
        project_id = pair.project_id
        tu_id, znp_id = pair.tu_document_id, pair.znp_document_id

        def copy(model, condition):
            rows = source.scalars(select(model).where(condition)).all()
            for row in rows:
                values = {column.key: getattr(row, column.key)
                          for column in model.__table__.columns}
                dest.add(model(**values))
            dest.flush()
            return len(rows)

        copy(m.Project, m.Project.id == project_id)
        copy(m.Document, m.Document.project_id == project_id)
        counts = {}
        for side, doc_id in (("tu", tu_id), ("znp", znp_id)):
            counts[side] = copy(m.Fragment, m.Fragment.document_id == doc_id)
            if not counts[side]:
                raise ValueError("Audit requires indexed fragments for both documents")
        # Analysis reads all existing requirements, verifications and findings
        # for the project; preserve IDs and human decisions in the clone.
        copy(m.TURequirement, m.TURequirement.project_id == project_id)
        copy(m.RequirementVerification, m.RequirementVerification.project_id == project_id)
        copy(m.Finding, m.Finding.project_id == project_id)
        dest.commit()
        return target, project_id, tu_id, znp_id, counts


def fresh_project(tu_path, znp_path):
    """Fresh production-parser extraction in RAM; no connection to project DB."""
    paths = (("tu", Path(tu_path), m.DocumentKind.tu),
             ("znp", Path(znp_path), m.DocumentKind.znp))
    for _, path, _ in paths:
        if path.suffix.lower() != ".docx" or not path.is_file():
            raise ValueError("File audit requires two existing DOCX files")
    def stable(value):
        return str(uuid5(NAMESPACE_URL, value))
    inputs = [(side, path, kind, path.read_bytes()) for side, path, kind in paths]
    project_id = stable("audit:" + ":".join(sha256(data).hexdigest()
                                            for _, _, _, data in inputs))
    target = create_engine("sqlite+pysqlite:///:memory:")
    try:
        Base.metadata.create_all(target)
        ids, counts = {}, {}
        with Session(target) as db:
            db.add(m.Project(id=project_id, name="Fresh offline DOCX audit"))
            db.flush()
            for side, path, kind, data in inputs:
                doc_id = stable(f"{project_id}:{side}")
                ids[side] = doc_id
                db.add(m.Document(id=doc_id, project_id=project_id, kind=kind,
                                  filename=path.name, stored_path=str(path.resolve()),
                                  mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document"))
                db.flush()
                blocks = extract_blocks(data, ".docx")
                if not blocks:
                    raise ValueError("No blocks extracted from DOCX")
                counts[side] = len(blocks)
                for block in blocks:
                    db.add(m.Fragment(id=stable(f"{doc_id}:{block.position}"),
                                      document_id=doc_id, page=block.page,
                                      position=block.position, text=block.text,
                                      block_type=block.block_type, section_path=block.section_path,
                                      container_id=block.container_id, bbox=block.bbox,
                                      extraction_method=block.extraction_method))
            db.commit()
        return target, project_id, ids["tu"], ids["znp"], counts
    except BaseException:
        target.dispose()
        raise


def failed_comparison_summary(trace, ledger):
    """Keep only fixed diagnostic fields; never save private prompts or quotes."""
    stages = trace.get("comparison_stages") or {}
    stage_counts = {}
    for name in ("matching", "coverage", "targeted", "contradictions"):
        stage_counts[name] = {
            k: v for k, v in (stages.get(name) or {}).items()
            if k in ("total", "checked", "unreviewed", "fulfilled", "uncovered",
                     "validated_links", "attempted", "limited", "limit_reached")
            and type(v) in (int, bool)
        }
    unreviewed = Counter()
    permitted = {"search_tu", "context_limit", "matching_budget", "llm_fallback",
                 "invalid_response", "compare_candidates"}
    for row in trace.get("agent_runs", []):
        if not row.get("model_checked"):
            for step in row.get("steps", []):
                tool = step.get("tool")
                unreviewed[tool if tool in permitted else "other"] += 1
    return {"comparison_stages": stage_counts,
            "unchecked_matching_step_counts": dict(unreviewed),
            "llm_usage": ledger.trace() if ledger is not None else trace.get("llm_usage")}


def run_scenario(args, count, scenario):
    started = perf_counter()
    if getattr(args, "tu", None) is not None:
        engine, project_id, tu_id, znp_id, counts = fresh_project(args.tu, args.znp)
    else:
        engine, project_id, tu_id, znp_id, counts = copy_project(args.pair)
    model = AuditModel(count, scenario)
    stages = []
    def progress(stage, current, total, clause):
        if not stages or stages[-1] != stage:
            stages.append(stage)
            print("audit", scenario, stage, file=sys.stderr, flush=True)

    result = {"scenario": scenario, "fragments": counts, "status": "incomplete"}
    original_failure = comparison_analysis._report_failed_ai_comparison

    def capture_failure(trace, ledger, *, mode):
        result["failure_diagnostics"] = failed_comparison_summary(trace, ledger)
        return original_failure(trace, ledger, mode=mode)

    try:
        # Force lexical mode: never download embeddings in this diagnostic.
        with Session(engine) as db, patch.object(
            comparison_analysis, "_report_failed_ai_comparison", capture_failure,
        ):
            agent = ZnPFirstAgent(ai_client=model)
            response = analyze_project_requirements(
                AnalyzeProjectRequirementsRequest(
                    project_id=project_id, tu_document_id=tu_id,
                    znp_document_id=znp_id, allow_incomplete_sources=True),
                db, agent, progress_callback=progress)
            trace = response.trace_info or {}
            result.update(status="completed_stub", llm_usage=trace.get("llm_usage"),
                          source_recovery={k: v for k, v in
                            trace.get("source_recovery", {}).items() if k != "roles"},
                          stub_stats=response.stats)
            result["structural_coverage"] = {
                name: {key: value for key, value in (trace.get(name) or {}).items()
                       if key in ("total_fragments", "atoms", "by_role", "unclassified_count",
                                  "unclassified_by_block_type", "excluded_by_reason",
                                  "review_hint_counts", "complete", "remaining_unreviewed_count")}
                for name in ("tu_source_coverage", "source_coverage")
            }
    except Exception as exc:
        # Do not leak document text, identifiers or exception payloads.
        result["error_type"] = type(exc).__name__
        result["http_status"] = getattr(exc, "status_code", None)
        detail = getattr(exc, "detail", None)
        if isinstance(detail, str):
            # Capture only the explicitly known numeric guard labels.
            import re
            match = re.search(r"\\b(matching_incomplete|coverage_incomplete):(\\d+)\\b", detail)
            if match:
                result["guard_failure"] = {"kind": match.group(1), "count": int(match.group(2))}
    finally:
        engine.dispose()
    result["phases"] = {key: dict(model.rows.get(key, {})) for key in
                        ("source_recovery", "atomization", "matching", "coverage",
                         "targeted", "contradictions")}
    result["unobserved_phases"] = [key for key, row in result["phases"].items()
                                   if not row.get("calls")]
    result["stages"] = stages
    result["totals"] = {key: sum(row.get(key, 0) for row in result["phases"].values())
                        for key in ("calls", "input_text_tokens", "input_with_100_overhead_estimate",
                                    "stub_output_tokens", "output_cap_tokens", "reservation_estimate",
                                    "exact_duplicate_calls", "compact_json_token_delta",
                                    "dictionary_roundtrip_calls", "dictionary_delta_vs_compact_tokens",
                                    "dictionary_if_smaller_delta_tokens")}
    result["elapsed_seconds"] = round(perf_counter() - started, 2)
    return result


def historical_usage(directory, tu_id, znp_id):
    """Match only explicitly identified document pairs; never read payload captures."""
    def short_hash(value):
        return sha256(value.encode("utf-8")).hexdigest()[:16]

    totals = defaultdict(Counter)
    matched = 0
    invalid_lines = 0
    for path in directory.rglob("events.jsonl"):
        rows = []
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                    if isinstance(row, dict):
                        rows.append(row)
                except ValueError:
                    invalid_lines += 1
        entries = [r for r in rows if r.get("event") == "comparison.entry"]
        # Do not mix process-level traces or ambiguous document pairs.
        if len(entries) != 1 or entries[0].get("tu_document_sha") != short_hash(tu_id) \
                or entries[0].get("znp_document_sha") != short_hash(znp_id):
            continue
        matched += 1
        for row in rows:
            phase = row.get("phase", "unknown")
            if phase not in ("source_recovery", "atomization", "matching", "coverage",
                             "targeted", "contradictions", "unknown", "other"):
                phase = "other"
            bucket = totals[phase]
            event = row.get("event")
            if event == "provider.http.attempt":
                bucket["http_attempts"] += 1
            if event == "provider.response.parsed":
                bucket["parsed_responses"] += 1
                for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                    value = row.get(key)
                    if type(value) is int and value >= 0:
                        bucket[key] += value
                if type(row.get("total_tokens")) is not int:
                    bucket["missing_total_usage"] += 1
            if event == "provider.http.error" or event == "provider.network.error":
                bucket["error_events"] += 1
    return {"matched_trace_files": matched, "invalid_json_lines": invalid_lines,
            "phases": {key: dict(value) for key, value in totals.items()},
            "limitations": "Diagnostic usage events only; not a billing statement; "
                           "unidentified or mixed-pair traces excluded."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pair")
    parser.add_argument("--tu", type=Path)
    parser.add_argument("--znp", type=Path)
    parser.add_argument("--tokenizer", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--history-dir", type=Path)
    parser.add_argument("--scenario", choices=("baseline", "expanded", "both"), default="both")
    parser.add_argument("--parallelism", type=int, choices=(1, 10, 50, 100), default=10)
    parser.add_argument("--max-calls", type=int, default=5600)
    parser.add_argument("--targeted-calls", type=int, default=394)
    parser.add_argument("--source-calls", type=int, default=428)
    args = parser.parse_args()
    if args.pair:
        if args.tu or args.znp:
            parser.error("--pair cannot be combined with --tu/--znp")
    elif not (args.tu and args.znp):
        parser.error("Use --pair or both --tu and --znp")
    if args.history_dir and not args.pair:
        parser.error("--history-dir requires --pair")
    from tokenizers import Tokenizer
    tokenizer = Tokenizer.from_file(str(args.tokenizer))
    def count(value):
        return len(tokenizer.encode(value, add_special_tokens=False).ids)

    # In-process settings only: no .env edits, no real model configured.
    os.environ.pop("DEEPSEEK_TRACE_DIR", None)
    os.environ.pop("DEEPSEEK_TRACE_CAPTURE_PAYLOADS", None)
    settings.deepseek_api_key = SecretStr("")
    settings.requirements_source_recovery_enabled = True
    settings.requirements_llm_source_recovery_calls = args.source_calls
    settings.requirements_llm_max_calls = args.max_calls
    settings.requirements_llm_targeted_calls = args.targeted_calls
    settings.requirements_llm_parallelism = args.parallelism
    settings.embedding_enabled = False
    report = {
        "kind": "offline_prompt_audit", "paid_calls": 0,
        "input_mode": "fresh_docx" if args.tu else "stored_pair",
        "input_sha256": {side: sha256(path.read_bytes()).hexdigest()
                         for side, path in (("tu", args.tu), ("znp", args.znp))}
                        if args.tu else None,
        "tokenizer_sha256": sha256(args.tokenizer.read_bytes()).hexdigest(),
        "token_count_method": "standalone system/user V4.1 tokenizer; +100 estimate; not API usage",
        "model": settings.deepseek_model,
        "settings": {"parallelism": args.parallelism, "max_calls": args.max_calls,
                     "targeted_calls": args.targeted_calls, "source_calls": args.source_calls,
                     "max_tokens": settings.deepseek_max_tokens,
                     "semantic_atomization": settings.requirements_semantic_atomization_enabled,
                     "embeddings": "lexical_only"},
        "limitations": ["stub decisions are not quality measurements",
                        "output counts are for stub answers, not real model",
                        "field and source-repetition attribution is non-additive, not realizable token savings",
                        "unobserved phases are not zero-cost in real runs",
                        "source dictionary tested only by exact round-trip, not model comprehension",
                        "dictionary deltas include the added instruction; only matching prompts measured"],
        "scenarios": [],
    }
    if args.history_dir:
        with SessionLocal() as db:
            pair = db.get(m.ComparisonPair, args.pair)
            if pair is None:
                raise ValueError("Comparison pair not found")
            report["historical_usage"] = historical_usage(
                args.history_dir, pair.tu_document_id, pair.znp_document_id)
    # SQL uses its own DBAPI connection; HTTP model calls and other HTTP are
    # explicitly forbidden, including unexpected code paths.
    args.out.parent.mkdir(parents=True, exist_ok=True)
    scenarios = ("baseline", "expanded") if args.scenario == "both" else (args.scenario,)
    with patch("httpx.Client.send", forbid_network), patch("httpx.AsyncClient.send", forbid_network), \
         patch("app.ai.deepseek.DeepSeekClient.complete", forbid_network), \
         patch("app.ai.deepseek.DeepSeekClient.complete_json", forbid_network):
        for scenario in scenarios:
            report["scenarios"].append(run_scenario(args, count, scenario))
            args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Report written:", args.out, flush=True)
    return 0 if all(r["status"] == "completed_stub" for r in report["scenarios"]) else 2


if __name__ == "__main__":
    raise SystemExit(main())
