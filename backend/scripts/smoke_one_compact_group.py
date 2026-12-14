"""Send exactly one current compact primary packet, using a saved real v1 request.

Default is a dry run. No DB changes, no automatic retries, no source truncation.
The input directory must contain the saved requests from offline acceptance.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
from app.ai.deepseek import DeepSeekAPIError, DeepSeekClient
from app.core.config import settings
from app.requirements.compact_payload import ID_PROMPT, POOL_PROMPT, compact_request
from app.requirements.grouped_matching import (
    GROUP_PROMPT, POINT_PROMPT, CONDITION_PROMPT, CONFLICT_FIRST_PROMPT, add_review_parts,
    validate_part_checks, split_reply, technical_content,
)
from scripts.benchmark_compact_requests import request_parts
from scripts.numeric_evidence import HINT_PROMPT, augment_packet, audit_quote_pairs

SUFFIX = "\nReturn exactly one valid JSON object. Do not use Markdown fences."


def expand_records(payload):
    pool = payload.get("record_pool", {})
    def expand(value):
        if isinstance(value, dict):
            if set(value) == {"record_ref"}:
                return expand(pool[value["record_ref"]])
            return {k: expand(v) for k, v in value.items()}
        if isinstance(value, list):
            return [expand(v) for v in value]
        return value
    return expand({k: v for k, v in payload.items() if k != "record_pool"})


def text_of(payload, item):
    return payload["text_pool"][item["text_id"]]


def quote_ok(payload, item, quote):
    if not isinstance(quote, str) or not quote.strip():
        return False
    if quote not in text_of(payload, item):
        return False
    refs = item["source_ids"]
    return bool(refs) and any(
        quote in text_of(payload, payload["source_pool"][sid]) for sid in refs
    )


def focus_control_available(payload, focus):
    """Known negative controls from the original PGU-236 acceptance pair."""
    atom_text = text_of(payload, focus).casefold()
    candidates = [text_of(payload, payload["tu_candidates"][rid]).casefold()
                  for rid in focus["candidate_ids"] + focus["context_candidate_ids"]]
    return (re.search(r"\b55\s*гц", atom_text) is not None
            and "слабого действия" in atom_text
            and any(re.search(r"\b50\s*±\s*0[,.]8\s*гц", t) for t in candidates)
            and any("сильного действия" in t or "арв сд" in t for t in candidates))


def prepare_packet(payload, clause, max_bytes, tokenizer=None, *, focused=False):
    if payload.get("phase") != "matching":
        return None
    atoms = payload["znp_atoms"]
    if len(atoms) < 2:
        return None
    focus = [a for a in atoms if a["clause_number"] == clause]
    if len(focus) != 1:
        return None
    ranked = {rid for a in atoms for rid in a["candidate_ids"]}
    if not ranked:
        return None
    # Do not silently substitute the old December 10 smoke without point context.
    sources = payload["source_pool"]
    for rid in ranked:
        refs = payload["tu_candidates"][rid].get("point_source_ids", [])
        if not refs or not all(sid in sources for sid in refs):
            return None
    if clause == "10.5" and not focus_control_available(payload, focus[0]):
        return None
    payload = json.loads(json.dumps(payload, ensure_ascii=False))
    if not focused:
        add_review_parts(payload)
    prompt = GROUP_PROMPT + POINT_PROMPT + (CONFLICT_FIRST_PROMPT if focused else CONDITION_PROMPT) + ID_PROMPT + POOL_PROMPT
    encoded, ids = compact_request(payload, records=True)
    if ids.decode(expand_records(json.loads(encoded))) != payload:
        raise ValueError("Compact roundtrip mismatch; no request permitted")
    input_bytes = len((prompt.rstrip() + SUFFIX).encode("utf-8")) + len(encoded.encode("utf-8"))
    if input_bytes > max_bytes:
        return None
    if input_bytes + 6000 + 256 > settings.requirements_grouped_context_tokens:
        return None
    estimate = None
    if tokenizer is not None:
        estimate = sum(len(tokenizer.encode(t, add_special_tokens=False).ids)
                       for t in (prompt.rstrip() + SUFFIX, encoded))
    return {
        "payload": payload, "focus": focus[0], "prompt": prompt,
        "encoded": encoded, "ids": ids, "input_bytes": input_bytes,
        "input_tokens_estimate": estimate, "ranked_requirements": len(ranked),
    }


def select_packet(source, clause, max_bytes, tokenizer=None, *, focused=False):
    if source.is_file():
        files = [source]
    elif source.is_dir():
        files = sorted(set(source.rglob("*-request.json")) | set(source.rglob("group-*.json")))
    else:
        raise SystemExit("Saved request directory/file does not exist. HTTP=0.")
    choices = []
    for path in files:
        if path.stat().st_size > 5_000_000:
            continue
        try:
            parts = request_parts(json.loads(path.read_text(encoding="utf-8-sig")))
        except (OSError, UnicodeError, ValueError):
            continue
        if not parts or parts[0] != "matching":
            continue
        packet = prepare_packet(parts[3], clause, max_bytes, tokenizer, focused=focused)
        if packet is not None:
            choices.append((path, packet))
    if not choices:
        raise SystemExit(
            "No eligible real primary packet: need a saved v1 request containing the "
            "selected clause and point_source_ids for all ranked TU candidates. HTTP=0."
        )
    # Prefer the smallest eligible package, not the most expensive one.
    return min(choices, key=lambda pair: pair[1]["input_bytes"])


class OnePost:
    """Hard request limit, including connection retries attempted by the client."""
    def __init__(self, http):
        self.http = http
        self.attempts = 0
        self.response = None
        self.status_code = None

    def post(self, *args, **kwargs):
        if self.attempts:
            raise DeepSeekAPIError("Smoke test: second HTTP attempt forbidden")
        self.attempts += 1
        response = self.http.post(*args, **kwargs)
        self.status_code = response.status_code
        try:
            self.response = response.json()
        except ValueError:
            self.response = {"body": response.text}
        return response


CONTEXT_COMPLAINT = re.compile(
    r"(?:не\s+(?:могу|может|удалось|уда[её]тся|получается)\s+"
    r"(?:\w+\s+){0,4}(?:раскрыть|понять|прочитать|разрешить|интерпретировать|восстановить)"
    r"|(?:непонятн\w*|некорректн\w*|недоступн\w*)\s+(?:json|ссылк\w*|структур\w*|идентификатор\w*)"
    r"|(?:record_pool|text_pool|record_ref|text_ref).{0,80}(?:недоступ|непонят|отсутств))", re.I)


def summarize(packet, answer):
    payload = packet["payload"]
    atoms = {a["id"]: a for a in payload["znp_atoms"]}
    replies = split_reply(answer, atoms)
    summary = {"atoms": len(atoms), "valid_rows": len(replies),
               "missing_or_invalid_rows": len(atoms) - len(replies),
               "proposed_links": 0, "allowed_candidate_links": 0,
               "exact_source_links": 0, "technical_role_errors": 0,
               "context_complaint_clauses": [], "focus_clause": packet["focus"]["clause_number"],
               "focus_links": [], "search_more_rows": 0}
    frequency = avr = False
    summary["condition_review_incomplete_clauses"] = []
    summary["focus_condition_checks"] = []
    for aid, reply in replies.items():
        atom = atoms[aid]
        if reply["role"] in {"metadata", "context"} and technical_content(text_of(payload, atom)):
            summary["technical_role_errors"] += 1
        if reply["search_more"]:
            summary["search_more_rows"] += 1
        reasons = [reply["role_reason"]]
        exact_links = []
        allowed = set(atom["candidate_ids"] + atom["context_candidate_ids"])
        for link in reply["links"]:
            summary["proposed_links"] += 1
            if not isinstance(link, dict):
                continue
            reasons.append(str(link.get("reasoning") or ""))
            rid = link.get("requirement_id")
            if not isinstance(rid, str) or rid not in allowed:
                continue
            summary["allowed_candidate_links"] += 1
            target = payload["tu_candidates"][rid]
            tq, zq = link.get("tu_quote"), link.get("znp_quote")
            exact = (link.get("relation") in {"supports", "partial", "conflicts"}
                     and quote_ok(payload, atom, zq) and len(zq) <= 600
                     and quote_ok(payload, target, tq))
            if exact:
                summary["exact_source_links"] += 1
                exact_links.append({"quote": zq})
            if aid == packet["focus"]["id"]:
                summary["focus_links"].append({"tu_clause": target["clause_number"],
                    "relation": link.get("relation"), "exact": exact,
                    "tu_quote": tq, "znp_quote": zq, "reasoning": link.get("reasoning")})
                if exact and link["relation"] == "conflicts":
                    t, z = tq.casefold(), zq.casefold()
                    frequency |= bool(re.search(r"\b50\s*±\s*0[,.]8\s*гц", t)
                                      and re.search(r"\b55\s*гц", z))
                    avr |= ("сильного действия" in t or "арв сд" in t) and "слабого действия" in z
        checks = (validate_part_checks(text_of(payload, atom), reply, exact_links)
                  if atom.get("review_parts") else [])
        if any(row["status"] in {"unreviewed", "uncertain"} for row in checks):
            summary["condition_review_incomplete_clauses"].append(atom["clause_number"])
        if aid == packet["focus"]["id"]:
            summary["focus_condition_checks"] = checks
        if any(CONTEXT_COMPLAINT.search(reason) for reason in reasons):
            summary["context_complaint_clauses"].append(atom["clause_number"])
    summary["focus_role"] = replies.get(packet["focus"]["id"], {}).get("role")
    summary["focus_role_reason"] = replies.get(packet["focus"]["id"], {}).get("role_reason")
    if summary["focus_clause"] == "10.5":
        summary["control_frequency_conflict"] = frequency
        summary["control_avr_conflict"] = avr
    summary["structural_pass"] = (
        summary["missing_or_invalid_rows"] == 0
        and summary["proposed_links"] == summary["allowed_candidate_links"] == summary["exact_source_links"]
        and summary["technical_role_errors"] == 0 and summary["exact_source_links"] > 0
        and not summary["condition_review_incomplete_clauses"]
    )
    # No complaint regex is not proof of correct semantic understanding.
    summary["semantic_controls_pass"] = (frequency and avr) if summary["focus_clause"] == "10.5" else None
    return summary


def save(path, data):
    with path.open("x", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--clause", default="10.5")
    parser.add_argument("--max-input-bytes", type=int, default=220000)
    parser.add_argument("--tokenizer", type=Path)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--legacy-checklist", action="store_true")
    parser.add_argument("--numeric-evidence-hints", action="store_true",
                        help="Experimental source-bound numeric index; no extra HTTP calls.")
    args = parser.parse_args()
    if not 1 <= args.max_input_bytes <= 500000:
        parser.error("--max-input-bytes must be between 1 and 500000")
    tokenizer = None
    if args.tokenizer:
        from tokenizers import Tokenizer
        tokenizer = Tokenizer.from_file(str(args.tokenizer))
    path, packet = select_packet(args.requests, args.clause, args.max_input_bytes, tokenizer,
                                 focused=not args.legacy_checklist)
    original_encoded = packet["encoded"]
    hint_bytes = 0
    if args.numeric_evidence_hints:
        if args.legacy_checklist:
            parser.error("--numeric-evidence-hints requires the focused prompt")
        try:
            packet["encoded"], _, hint_bytes = augment_packet(original_encoded)
        except ValueError as exc:
            raise SystemExit(str(exc) + " HTTP=0.") from exc
        packet["prompt"] += HINT_PROMPT
        texts = (packet["prompt"].rstrip() + SUFFIX, packet["encoded"])
        packet["input_bytes"] = sum(len(t.encode("utf-8")) for t in texts)
        if (packet["input_bytes"] > args.max_input_bytes
                or packet["input_bytes"] + 6256 > settings.requirements_grouped_context_tokens):
            raise SystemExit(
                f"Augmented packet exceeds input budget ({packet['input_bytes']} bytes). HTTP=0."
            )
        if tokenizer is not None:
            packet["input_tokens_estimate"] = sum(
                len(tokenizer.encode(t, add_special_tokens=False).ids) for t in texts
            )
    config = settings.model_copy(update={
        "deepseek_max_tokens": 6000,
        "deepseek_thinking": "disabled",
        "deepseek_timeout_seconds": max(180, settings.deepseek_timeout_seconds),
    })
    plan = {"file": str(path), "clause": args.clause, "atoms": len(packet["payload"]["znp_atoms"]),
            "ranked_tu_requirements_with_point_context": packet["ranked_requirements"],
            "input_bytes": packet["input_bytes"], "estimated_input_tokens": packet["input_tokens_estimate"],
            "max_output_tokens": 6000, "model": config.deepseek_model,
            "request_sha256": hashlib.sha256((packet["prompt"] + "\0" + packet["encoded"]).encode()).hexdigest(),
            "max_http_attempts": 1,
            "numeric_evidence_hints": args.numeric_evidence_hints, "hint_bytes": hint_bytes}
    print(json.dumps({"plan": plan, "executing": args.execute}, ensure_ascii=False), flush=True)
    if not args.execute:
        return
    if config.deepseek_model != "deepseek-flash":
        raise SystemExit("Expected deepseek-flash from the previous acceptance; HTTP=0.")
    if not config.deepseek_api_key.get_secret_value().strip():
        raise SystemExit("DEEPSEEK_API_KEY is missing; HTTP=0.")
    # Exclusive directory prevents accidental re-execution after uncertain delivery.
    args.out.mkdir(parents=True, exist_ok=False)
    save(args.out / "request.json", {**plan, "system_prompt": packet["prompt"],
                                     "user_prompt": packet["encoded"]})
    started = time.monotonic()
    with httpx.Client(transport=httpx.HTTPTransport(retries=0), follow_redirects=False) as http:
        one = OnePost(http)
        client = DeepSeekClient(config=config, http_client=one)
        try:
            answer = client.complete_json(system_prompt=packet["prompt"], user_prompt=packet["encoded"])
            decoded = packet["ids"].decode(answer)
            summary = summarize(packet, decoded)
            if args.numeric_evidence_hints:
                findings = audit_quote_pairs(json.loads(original_encoded), answer)
                save(args.out / "numeric_evidence_audit.json", findings)
                summary["numeric_evidence_flagged_links"] = sum(bool(f["issues"]) for f in findings)
            save(args.out / "decoded_answer.json", decoded)
        except Exception as exc:
            summary = {"error_type": type(exc).__name__, "error": str(exc)[:300],
                       "structural_pass": False}
        if one.response is not None:
            save(args.out / "provider_response.json", one.response)
        usage = one.response.get("usage") if isinstance(one.response, dict) else None
        result = {**summary, "http_attempts": one.attempts, "http_status": one.status_code,
                  "usage": usage, "seconds": round(time.monotonic() - started, 2)}
        save(args.out / "summary.json", result)
        print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
        if "error_type" in summary:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
