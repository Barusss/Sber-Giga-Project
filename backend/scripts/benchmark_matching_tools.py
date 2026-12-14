"""Native tool-calling experiment on one saved real comparison packet.

Dry-run by default; --execute permits at most two HTTP attempts total.
One optional model-selected tool round, then one final answer. No DB writes.
Saved prompts and replies are private diagnostics, not repository artifacts.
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
from app.ai.deepseek import DeepSeekAPIError, DeepSeekResponseError, DeepSeekClient
from app.core.config import settings
from app.requirements.matching_tools import MATCHING_TOOLS, TOOL_PROMPT, MatchingTools
from scripts.smoke_one_compact_group import select_packet, summarize, save

MAX_TOOL_CALLS = 12
MAX_TOOL_BYTES = 100_000


def wire(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


class BoundedHTTP:
    def __init__(self, http):
        self.http = http
        self.attempts = 0
        self.responses = []

    def post(self, *args, **kwargs):
        if self.attempts >= 2:
            raise DeepSeekAPIError("Tool benchmark HTTP attempt budget exhausted.")
        self.attempts += 1
        try:
            response = self.http.post(*args, **kwargs)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            # The production client normally retries safe connection setup.
            # This controlled experiment must never retry even a failed setup.
            raise DeepSeekAPIError("Tool benchmark connection failed; not retried.") from exc
        try:
            body = response.json()
        except ValueError:
            body = {"body": response.text}
        self.responses.append({"status": response.status_code, "body": body})
        return response


def prompt_messages(packet):
    return [
        {"role": "system", "content": packet["prompt"] + TOOL_PROMPT
         + "\nИтоговый ответ должен быть одним JSON-объектом без Markdown."},
        {"role": "user", "content": packet["encoded"]},
    ]


def run_tool_round(packet, client, *, context_bytes, trace=None):
    """Native auto choice; no fabricated calls and no forced control IDs."""
    trace = {} if trace is None else trace
    messages = prompt_messages(packet)
    trace["messages"] = messages
    reports = []
    trace["tool_reports"] = reports
    tools = MatchingTools(json.loads(packet["encoded"]))
    first = client.complete_tool_turn(messages=messages, tools=MATCHING_TOOLS, tool_choice="auto")
    calls = first.get("tool_calls") or []
    trace["requested_tool_calls"] = len(calls)
    if calls:
        if len(calls) > MAX_TOOL_CALLS:
            raise DeepSeekResponseError("Tool call count exceeds benchmark limit.")
        call_ids = set()
        # Validate all native call IDs before invoking a function.
        for call in calls:
            if (not isinstance(call, dict) or call.get("type") != "function"
                    or not isinstance(call.get("id"), str) or not call["id"]
                    or call["id"] in call_ids or not isinstance(call.get("function"), dict)):
                raise DeepSeekResponseError("Malformed native tool call.")
            call_ids.add(call["id"])
        assistant = {k: v for k, v in first.items()
                     if k in {"role", "content", "tool_calls", "reasoning_content"}}
        assistant["role"] = "assistant"
        messages.append(assistant)
        tool_bytes = 0
        for call in calls:
            function = call["function"]
            output, report = tools.execute(function.get("name"), function.get("arguments"))
            content = wire(output)
            tool_bytes += len(content.encode("utf-8"))
            reports.append({**report, "call_id": call["id"],
                            "output_bytes": len(content.encode("utf-8"))})
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": content})
        trace["tool_bytes"] = tool_bytes
        if tool_bytes > MAX_TOOL_BYTES:
            raise DeepSeekResponseError("Tool outputs exceed benchmark byte budget; no follow-up sent.")
        # Include the full conversation and schemas in the same conservative guard
        # as grouped matching. Do not silently cut source evidence.
        if len(wire(messages).encode("utf-8")) + len(wire(MATCHING_TOOLS).encode("utf-8")) + 6256 > context_bytes:
            raise DeepSeekResponseError("Tool follow-up exceeds configured context budget.")
        final = client.complete_tool_turn(messages=messages, tools=MATCHING_TOOLS, tool_choice="none")
    else:
        final = first
    trace["final_message"] = final
    try:
        answer = json.loads(final["content"])
    except (KeyError, TypeError, ValueError):
        raise DeepSeekResponseError("Final tool benchmark answer is not JSON.") from None
    if not isinstance(answer, dict):
        raise DeepSeekResponseError("Final tool benchmark answer is not a JSON object.")
    return packet["ids"].decode(answer)


def tool_metrics(packet, trace):
    reports = trace.get("tool_reports", [])
    successful = [r for r in reports if r["success"]]
    focus_id = packet["ids"].forward[packet["focus"]["id"]]
    touched = set()
    for report in successful:
        if report["atom_id"] == focus_id:
            touched.update(report["requirement_ids"])
    ranked = packet["focus"]["candidate_ids"]
    return {
        "requested": trace.get("requested_tool_calls", 0),
        "executed": len(reports),
        "successful": len(successful),
        "failed": len(reports) - len(successful),
        "by_tool": {name: {
            "requested": sum(r["tool"] == name for r in reports),
            "successful": sum(r["tool"] == name for r in successful),
        } for name in ("get_candidate_context", "verify_params")},
        "focus_ranked_candidates_inspected": [
            {"rank": i, "clause": packet["payload"]["tu_candidates"][rid]["clause_number"]}
            for i, rid in enumerate(ranked, 1)
            if packet["ids"].forward[rid] in touched],
        "tool_calls": reports,
    }


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--clause", default="10.5")
    parser.add_argument("--thinking", choices=("disabled", "enabled"), default="disabled")
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    source, packet = select_packet(args.requests, args.clause, 220000, focused=True)
    messages = prompt_messages(packet)
    size = len(wire(messages).encode("utf-8")) + len(wire(MATCHING_TOOLS).encode("utf-8"))
    if size + 6256 > settings.requirements_grouped_context_tokens:
        raise SystemExit("Initial prompt exceeds configured context budget. HTTP=0.")
    config = settings.model_copy(update={"deepseek_max_tokens": 6000,
                                         "deepseek_thinking": args.thinking,
                                         "deepseek_timeout_seconds": max(180, settings.deepseek_timeout_seconds)})
    plan = {"source": str(source), "atoms": len(packet["payload"]["znp_atoms"]),
            "clause": args.clause, "model": config.deepseek_model, "thinking": args.thinking,
            "initial_bytes": size, "max_http_attempts": 2, "max_tool_calls": MAX_TOOL_CALLS,
            "max_tool_output_bytes": MAX_TOOL_BYTES,
            "request_sha256": hashlib.sha256(wire(messages).encode("utf-8")).hexdigest()}
    print(json.dumps({"plan": plan, "executing": args.execute}, ensure_ascii=False), flush=True)
    if not args.execute:
        return
    if not config.deepseek_api_key.get_secret_value().strip():
        raise SystemExit("DEEPSEEK_API_KEY is missing. HTTP=0.")
    args.out.mkdir(parents=True, exist_ok=False)
    save(args.out / "plan.json", plan)
    trace = {}
    started = time.monotonic()
    with httpx.Client(transport=httpx.HTTPTransport(retries=0), follow_redirects=False) as http:
        bounded = BoundedHTTP(http)
        client = DeepSeekClient(config=config, http_client=bounded)
        try:
            answer = run_tool_round(packet, client, context_bytes=settings.requirements_grouped_context_tokens,
                                    trace=trace)
            save(args.out / "decoded_answer.json", answer)
            result = summarize(packet, answer)
        except Exception as exc:
            result = {"error_type": type(exc).__name__, "error": str(exc)[:300],
                      "structural_pass": False, "semantic_controls_pass": False}
        save(args.out / "trace.json", trace)
        save(args.out / "provider_responses.json", bounded.responses)
        usage = [r["body"].get("usage") for r in bounded.responses if isinstance(r["body"], dict)]
        result.update({"tools": tool_metrics(packet, trace), "http_attempts": bounded.attempts,
                       "usage_by_response": usage, "seconds": round(time.monotonic() - started, 2)})
        result["usage_total"] = {key: sum(u.get(key, 0) for u in usage if isinstance(u, dict))
                                 for key in ("prompt_tokens", "completion_tokens", "total_tokens")}
        result["usage_complete"] = len(usage) == bounded.attempts and all(
            isinstance(u, dict) and type(u.get("total_tokens")) is int for u in usage)
        save(args.out / "summary.json", result)
        print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
        if "error_type" in result:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
