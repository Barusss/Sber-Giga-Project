"""Controlled A/B benchmark of primary matching on saved v1 packets.

Dry-run by default. Local inputs, private output, no database writes. The
existing production prompts, compact format and read-only tools are reused.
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
from app.ai.deepseek import DeepSeekClient, DeepSeekResponseError
from app.core.config import settings
from app.requirements.compact_payload import ID_PROMPT, POOL_PROMPT, compact_request
from app.requirements.grouped_matching import (
    GROUP_PROMPT, POINT_PROMPT, CONDITION_PROMPT, CONFLICT_FIRST_PROMPT,
    add_review_parts, split_reply, validate_part_checks,
)
from app.requirements.matching_tools import MATCHING_TOOLS, TOOL_PROMPT, MatchingTools, expand_records
from scripts.benchmark_compact_requests import request_parts
from scripts.benchmark_matching_tools import (
    MAX_TOOL_CALLS, MAX_TOOL_BYTES, prompt_messages, run_tool_round, wire,
)
from scripts.smoke_one_compact_group import SUFFIX, quote_ok, save, text_of

MODES = ("plain", "focused", "review-parts", "independent-tools",
         "native-tools", "focused-thinking", "native-tools-thinking")
RESERVE = 1024  # estimation margin, NOT a provider billing guarantee


class StopSuite(RuntimeError):
    """Stop all further requests, including other cases."""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def prepare(payload, mode):
    if mode not in MODES or payload.get("phase") != "matching":
        raise ValueError("Unsupported benchmark mode or phase.")
    payload = json.loads(json.dumps(payload, ensure_ascii=False))
    atoms = payload["znp_atoms"]
    if not atoms or len({a["id"] for a in atoms}) != len(atoms):
        raise ValueError("Empty packet or duplicate atom IDs.")
    for atom in atoms:
        for rid in atom["candidate_ids"] + atom["context_candidate_ids"]:
            if rid not in payload["tu_candidates"]:
                raise ValueError("Unknown candidate in original packet.")
        for rid in atom["candidate_ids"]:
            refs = payload["tu_candidates"][rid].get("point_source_ids", [])
            if not refs or not all(sid in payload["source_pool"] for sid in refs):
                raise ValueError("Ranked candidate lacks original point context.")
    extra = ""
    if mode == "review-parts":
        add_review_parts(payload)
        extra = CONDITION_PROMPT
    elif mode != "plain":
        extra = CONFLICT_FIRST_PROMPT
    prompt = GROUP_PROMPT + POINT_PROMPT + extra + ID_PROMPT + POOL_PROMPT
    encoded, ids = compact_request(payload, records=True)
    if ids.decode(expand_records(json.loads(encoded))) != payload:
        raise ValueError("Lossless roundtrip failed.")
    return {"payload": payload, "prompt": prompt, "encoded": encoded, "ids": ids}


def native_messages(packet, rounds):
    return [
        {"role": "system", "content": packet["prompt"] + TOOL_PROMPT
         + "\nРазрешено не более " + str(rounds) + " раундов вызова функций. "
         "Рассмотри весь пакет. Вызывай функции только при необходимости. "
         "После необходимых вызовов верни итоговый JSON без Markdown."},
        {"role": "user", "content": packet["encoded"]},
    ]


def strict_answer(packet, message):
    if message.get("tool_calls"):
        raise DeepSeekResponseError("Unexpected tools instead of final answer.")
    try:
        answer = json.loads(message.get("content"))
    except (TypeError, ValueError):
        raise DeepSeekResponseError("Final answer is not strict JSON.") from None
    if not isinstance(answer, dict):
        raise DeepSeekResponseError("Final answer is not an object.")
    return packet["ids"].decode(answer)


def native_run(packet, client, rounds, trace, *, thinking=False):
    """Real multi-turn tool protocol; no forced calls or fabricated answers."""
    messages = native_messages(packet, rounds)
    trace["messages"] = messages
    reports = trace["tool_reports"] = []
    tools = MatchingTools(json.loads(packet["encoded"]))
    seen = set()
    tool_bytes = 0
    trace["tool_bytes"] = 0
    for turn in range(rounds + 1):
        message = client.complete_tool_turn(messages=messages, tools=MATCHING_TOOLS,
                                            tool_choice="auto")
        calls = message.get("tool_calls") or []
        if not calls:
            trace["final_message"] = message
            return strict_answer(packet, message)
        if not isinstance(calls, list):
            raise DeepSeekResponseError("Malformed native calls.")
        if turn == rounds:
            raise DeepSeekResponseError("Tool round budget exhausted; no more calls executed.")
        if len(reports) + len(calls) > MAX_TOOL_CALLS:
            raise DeepSeekResponseError("Tool call count exceeds budget.")
        for call in calls:
            if (not isinstance(call, dict) or call.get("type") != "function"
                    or not isinstance(call.get("id"), str) or not call["id"]
                    or call["id"] in seen or not isinstance(call.get("function"), dict)):
                raise DeepSeekResponseError("Invalid or duplicate tool call ID.")
            seen.add(call["id"])
        assistant = {k: v for k, v in message.items()
                     if k in {"role", "content", "tool_calls", "reasoning_content"}}
        assistant["role"] = "assistant"
        if thinking and not isinstance(assistant.get("reasoning_content"), str):
            raise DeepSeekResponseError("Missing reasoning state for native continuation.")
        messages.append(assistant)
        for call in calls:
            fn = call["function"]
            output, report = tools.execute(fn.get("name"), fn.get("arguments"))
            content = wire(output)
            size = len(content.encode("utf-8"))
            tool_bytes += size
            reports.append({**report, "call_id": call["id"], "output_bytes": size})
            trace["tool_bytes"] = tool_bytes
            if tool_bytes > MAX_TOOL_BYTES:
                raise DeepSeekResponseError("Cumulative tool bytes exceeded; no continuation.")
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": content})
    raise AssertionError("Unreachable")


def assess_structure(packet, answer):
    """Provenance and response contract only. NOT a semantic quality score."""
    payload = packet["payload"]
    atoms = {a["id"]: a for a in payload["znp_atoms"]}
    replies = split_reply(answer, atoms)
    raw = answer.get("links", [])
    raw = raw if isinstance(raw, list) else []
    links = []
    incomplete = []
    for aid, row in replies.items():
        atom = atoms[aid]
        allowed = set(atom["candidate_ids"] + atom["context_candidate_ids"])
        exact_links = []
        for index, link in enumerate(row["links"]):
            result = {"atom_id": aid, "link_index": index, "scope_ok": False,
                      "exact_quotes": False, "relation_ok": False}
            if isinstance(link, dict):
                rid = link.get("requirement_id")
                result.update(requirement_id=rid, relation=link.get("relation"))
                result["scope_ok"] = isinstance(rid, str) and rid in allowed
                result["relation_ok"] = link.get("relation") in ("supports", "partial", "conflicts")
                zq, tq = link.get("znp_quote"), link.get("tu_quote")
                if result["scope_ok"]:
                    result["exact_quotes"] = (
                        isinstance(zq, str) and len(zq) <= 600
                        and quote_ok(payload, atom, zq)
                        and quote_ok(payload, payload["tu_candidates"][rid], tq))
                if all(result[key] for key in ("scope_ok", "relation_ok", "exact_quotes")):
                    exact_links.append({"quote": zq})
            links.append(result)
        if atom.get("review_parts"):
            checks = validate_part_checks(text_of(payload, atom), row, exact_links)
            if any(c["status"] in ("unreviewed", "uncertain") for c in checks):
                incomplete.append(aid)
    valid = sum(all(row[k] for k in ("scope_ok", "relation_ok", "exact_quotes")) for row in links)
    return {
        "atoms": len(atoms), "valid_rows": len(replies), "raw_rows": len(raw),
        "missing_or_invalid_atom_ids": sorted(set(atoms) - set(replies)),
        "proposed_links_in_valid_rows": len(links), "valid_source_links": valid,
        "links": links, "incomplete_part_review": incomplete,
        "search_more_rows": sum(row["search_more"] for row in replies.values()),
        "structural_pass": len(raw) == len(replies) == len(atoms) and valid == len(links),
        "semantic_quality": "not_adjudicated",
    }


def first_body(packet, mode, model, output, rounds):
    thinking = "enabled" if mode.endswith("-thinking") else "disabled"
    body = {"model": model, "thinking": {"type": thinking},
            "max_tokens": output, "stream": False}
    if thinking == "disabled":
        body["temperature"] = 0
    if mode == "independent-tools":
        body["messages"] = prompt_messages(packet)
    elif mode.startswith("native-tools"):
        body["messages"] = native_messages(packet, rounds)
    else:
        body["messages"] = [{"role": "system", "content": packet["prompt"].rstrip() + SUFFIX},
                            {"role": "user", "content": packet["encoded"]}]
        body["response_format"] = {"type": "json_object"}
    if mode == "independent-tools" or mode.startswith("native-tools"):
        body.update(tools=MATCHING_TOOLS, tool_choice="auto")
    return body


def estimate(body, tokenizer):
    # Tokenization of the serialized request is a proxy for the API template.
    if tokenizer is None:
        return None
    return len(tokenizer.encode(wire(body), add_special_tokens=False).ids) + body["max_tokens"] + RESERVE


class Budget:
    def __init__(self, max_http, max_tokens):
        self.max_http, self.max_tokens = max_http, max_tokens
        self.attempts = self.reserved = self.actual = 0

    def before(self, reserve):
        if self.attempts >= self.max_http or max(self.reserved, self.actual) + reserve > self.max_tokens:
            raise StopSuite("Suite budget reached before next send.")
        self.attempts += 1
        self.reserved += reserve

    def after(self, usage):
        if not isinstance(usage, dict) or type(usage.get("total_tokens")) is not int or usage["total_tokens"] < 0:
            raise StopSuite("Provider usage unavailable; stop rather than assume zero cost.")
        self.actual += usage["total_tokens"]
        if self.actual > self.max_tokens:
            raise StopSuite("Reported provider usage exceeded the estimate budget; stop.")


class CaptureHTTP:
    def __init__(self, http, directory, budget, tokenizer, max_bytes, max_attempts):
        self.http, self.directory, self.budget = http, directory, budget
        self.tokenizer, self.max_bytes, self.max_attempts = tokenizer, max_bytes, max_attempts
        self.attempts = 0
        self.responses = []

    def post(self, url, *, json, **kwargs):
        body = json
        size = len(wire(body).encode("utf-8"))
        if size > self.max_bytes or size + body["max_tokens"] + RESERVE > settings.requirements_grouped_context_tokens:
            raise StopSuite("Request exceeds configured byte/context guard.")
        if self.attempts >= self.max_attempts:
            raise StopSuite("Cell HTTP attempt budget exhausted.")
        self.budget.before(estimate(body, self.tokenizer))
        self.attempts += 1
        stem = f"http-{self.attempts:02d}"
        save(self.directory / (stem + "-request.json"), body)  # no headers or key
        started = time.monotonic()
        try:
            response = self.http.post(url, json=body, **kwargs)
        except httpx.RequestError as exc:
            save(self.directory / (stem + "-error.json"), {"error_type": type(exc).__name__})
            raise StopSuite("Transport failure; delivery uncertain, no retry.") from exc
        try:
            raw = response.json()
        except ValueError:
            raw = {"unparsed_body": response.text}
        entry = {"status": response.status_code, "body": raw,
                 "seconds": round(time.monotonic() - started, 3)}
        save(self.directory / (stem + "-response.json"), entry)
        self.responses.append(entry)
        if response.status_code != 200:
            raise StopSuite(f"HTTP {response.status_code}; no retry.")
        if not isinstance(raw, dict):
            raise StopSuite("Malformed provider response.")
        self.budget.after(raw.get("usage"))
        choices = raw.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise DeepSeekResponseError("Missing provider choice.")
        choice = choices[0]
        if choice.get("finish_reason") not in ("stop", "tool_calls"):
            raise DeepSeekResponseError("Provider did not finish normally.")
        msg = choice.get("message")
        if not isinstance(msg, dict):
            raise DeepSeekResponseError("Missing provider message.")
        if bool(msg.get("tool_calls")) != (choice.get("finish_reason") == "tool_calls"):
            raise DeepSeekResponseError("Inconsistent provider tool finish reason.")
        if msg.get("tool_calls") and not body.get("tools"):
            raise DeepSeekResponseError("Unexpected native calls in JSON-only request.")
        return response


def execute_cell(packet, mode, client, rounds, trace):
    if mode == "independent-tools":
        return run_tool_round(packet, client, context_bytes=settings.requirements_grouped_context_tokens,
                              trace=trace)
    if mode.startswith("native-tools"):
        return native_run(packet, client, rounds, trace, thinking=mode.endswith("-thinking"))
    content = client.complete(system_prompt=packet["prompt"], user_prompt=packet["encoded"], json_mode=True)
    return strict_answer(packet, {"content": content})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", type=Path, action="append", required=True, help="Exact saved v1 matching request; repeatable")
    parser.add_argument("--modes", nargs="+", choices=MODES, default=list(MODES))
    parser.add_argument("--repeat", type=int, choices=range(1, 4), default=1)
    parser.add_argument("--rounds", type=int, choices=range(1, 5), default=2)
    parser.add_argument("--model", default="deepseek-flash")
    parser.add_argument("--output-tokens", type=int, default=6000)
    parser.add_argument("--max-input-bytes", type=int, default=320000)
    parser.add_argument("--tokenizer", type=Path, help="Local tokenizer.json, no download")
    parser.add_argument("--max-http", type=int)
    parser.add_argument("--max-tokens", type=int, help="Aggregate estimated tokens incl. output reserves")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.output_tokens <= 16000 or not 1 <= args.max_input_bytes <= 500000:
        parser.error("Invalid per-request limits.")
    if len(set(args.modes)) != len(args.modes):
        parser.error("Duplicate modes.")
    if args.execute and not (args.tokenizer and args.max_http and args.max_http > 0
                             and args.max_tokens and args.max_tokens > 0):
        parser.error("Execute requires local tokenizer and explicit positive aggregate budgets.")
    tokenizer = None
    if args.tokenizer:
        from tokenizers import Tokenizer
        tokenizer = Tokenizer.from_file(str(args.tokenizer))
    cells, planned, seen = [], [], set()
    for index, path in enumerate(args.case, 1):
        raw = path.read_bytes()
        sha = digest(raw)
        if sha in seen:
            parser.error("Duplicate case content; use --repeat instead.")
        seen.add(sha)
        parts = request_parts(json.loads(raw.decode("utf-8-sig")))
        if not parts or parts[0] != "matching":
            parser.error("Each case must be an original v1 matching request.")
        for mode in args.modes:
            packet = prepare(parts[3], mode)
            body = first_body(packet, mode, args.model, args.output_tokens, args.rounds)
            size = len(wire(body).encode("utf-8"))
            if size > args.max_input_bytes or size + args.output_tokens + RESERVE > settings.requirements_grouped_context_tokens:
                parser.error("Initial request exceeds byte/context guard.")
            attempts = 2 if mode == "independent-tools" else args.rounds + 1 if mode.startswith("native-tools") else 1
            for repetition in range(1, args.repeat + 1):
                cell = {"id": f"case-{index:03d}-{mode}-r{repetition}", "case_sha256": sha,
                        "mode": mode, "repetition": repetition, "atoms": len(packet["payload"]["znp_atoms"]),
                        "initial_request_sha256": digest(wire(body).encode("utf-8")),
                        "initial_bytes": size, "initial_estimated_reservation": estimate(body, tokenizer),
                        "max_http": attempts}
                planned.append(cell)
                cells.append((cell, packet))
    plan = {"model": args.model, "output_tokens": args.output_tokens, "native_rounds": args.rounds,
            "max_input_bytes": args.max_input_bytes, "max_http": args.max_http, "max_tokens": args.max_tokens,
            "cells": planned, "maximum_possible_http": sum(c["max_http"] for c in planned),
            "initial_reservation_sum": sum(c["initial_estimated_reservation"] or 0 for c in planned) if tokenizer else None}
    if args.execute:
        if len(cells) > args.max_http or plan["initial_reservation_sum"] > args.max_tokens:
            parser.error("Budget does not even cover all initial calls; reduce the matrix.")
        if not settings.deepseek_api_key.get_secret_value().strip():
            parser.error("Missing API key.")
    args.out.mkdir(parents=True, exist_ok=False)
    save(args.out / "plan.json", plan)
    print(json.dumps({"cells": len(cells), "maximum_possible_http": plan["maximum_possible_http"],
                      "initial_reservation_sum": plan["initial_reservation_sum"], "execute": args.execute}))
    if not args.execute:
        return
    budget = Budget(args.max_http, args.max_tokens)
    results = []
    stopped = None
    with httpx.Client(transport=httpx.HTTPTransport(retries=0), follow_redirects=False) as http:
        for cell, packet in cells:
            directory = args.out / cell["id"]
            directory.mkdir()
            trace = {}
            mode = cell["mode"]
            config = settings.model_copy(update={"deepseek_model": args.model,
                                                 "deepseek_thinking": "enabled" if mode.endswith("-thinking") else "disabled",
                                                 "deepseek_max_tokens": args.output_tokens,
                                                 "deepseek_timeout_seconds": max(180, settings.deepseek_timeout_seconds)})
            capture = CaptureHTTP(http, directory, budget, tokenizer, args.max_input_bytes, cell["max_http"])
            client = DeepSeekClient(config=config, http_client=capture)
            started = time.monotonic()
            result = {**cell}
            try:
                answer = execute_cell(packet, mode, client, args.rounds, trace)
                save(directory / "decoded_answer.json", answer)
                result.update(assess_structure(packet, answer))
                result["status"] = "answered"
            except StopSuite as exc:
                stopped = str(exc)
                result.update(status="stopped", error=stopped)
            except DeepSeekResponseError as exc:
                # A normally billed but malformed/truncated response is an
                # experimental failure, not a reason to retry this cell.
                result.update(status="model_error", error=str(exc))
            except Exception as exc:
                stopped = type(exc).__name__
                result.update(status="stopped", error_type=stopped)
            save(directory / "trace.json", trace)
            result.update(http_attempts=capture.attempts, seconds=round(time.monotonic() - started, 3),
                          tool_reports=trace.get("tool_reports", []), tool_bytes=trace.get("tool_bytes", 0),
                          usage=[r["body"].get("usage") for r in capture.responses if isinstance(r["body"], dict)],
                          finish_reasons=[r["body"]["choices"][0].get("finish_reason")
                                          for r in capture.responses if isinstance(r["body"], dict)
                                          and r["body"].get("choices") and isinstance(r["body"]["choices"][0], dict)])
            save(directory / "summary.json", result)
            results.append(result)
            print(json.dumps({"cell": cell["id"], "status": result["status"], "http": capture.attempts}), flush=True)
            if stopped:
                break
    save(args.out / "summary.json", {"results": results, "stopped": stopped,
                                    "not_run": [c["id"] for c in planned[len(results):]],
                                    "http_attempts": budget.attempts, "reported_tokens": budget.actual,
                                    "estimated_reservations": budget.reserved})
    if stopped:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
