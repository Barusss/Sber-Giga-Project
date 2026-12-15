"""Offline acceptance of the research harness, not a model-quality claim."""
import copy
import json

import httpx
import pytest

from app.ai.deepseek import DeepSeekAPIError, DeepSeekClient
from app.core.config import Settings
from scripts.benchmark_matching_suite import (
    DEFAULT_VARIANTS, VARIANTS, BudgetHTTP, aggregate, digest, initial_body, load_cases,
    make_plan, reservation, run_job, score, validate_gold, variant_packet, wire,
)
from scripts.benchmark_matching_tools import run_tool_round
from scripts.smoke_one_compact_group import expand_records, prepare_packet


@pytest.fixture
def case():
    # Deliberately not the historical control clause 10.5.
    texts = {"t1": "Номинальная частота 50 Гц; воздушное охлаждение",
             "t2": "Номинальная частота 55 Гц; воздушное охлаждение",
             "t3": "Предусмотреть два независимых ввода",
             "t4": "Предусмотреть два независимых ввода",
             "t5": "Другой объект, частота 60 Гц"}
    payload = {
        "phase": "matching",
        "text_pool": texts,
        "source_pool": {f"s{i}": {"text_id": f"t{i}"} for i in range(1, 6)},
        "tu_candidates": {
            "tu-a": {"clause_number": "1", "text_id": "t1",
                     "source_ids": ["s1"], "point_source_ids": ["s1"]},
            "tu-b": {"clause_number": "2", "text_id": "t3",
                     "source_ids": ["s3"], "point_source_ids": ["s3"]},
            "tu-c": {"clause_number": "3", "text_id": "t5",
                     "source_ids": ["s5"], "point_source_ids": ["s5"]},
        },
        "znp_atoms": [
            {"id": "znp-a", "clause_number": "7.1", "text_id": "t2",
             "source_ids": ["s2"], "candidate_ids": ["tu-a", "tu-c"],
             "context_candidate_ids": []},
            {"id": "znp-b", "clause_number": "7.2", "text_id": "t4",
             "source_ids": ["s4"], "candidate_ids": ["tu-b"],
             "context_candidate_ids": []},
        ],
    }
    gold = [
        {"id": "frequency", "atom_id": "znp-a", "requirement_id": "tu-a",
         "relation": "conflicts", "tu_anchor": "50 Гц", "znp_anchor": "55 Гц"},
        {"id": "cooling", "atom_id": "znp-a", "requirement_id": "tu-a",
         "relation": "supports", "tu_anchor": "воздушное охлаждение",
         "znp_anchor": "воздушное охлаждение"},
        {"id": "inputs", "atom_id": "znp-b", "requirement_id": "tu-b",
         "relation": "supports", "tu_anchor": "два независимых ввода",
         "znp_anchor": "два независимых ввода"},
    ]
    focus = prepare_packet(payload, "7.1", 220000, focused=True, require_focus_controls=False)
    checklist = prepare_packet(payload, "7.1", 220000, focused=False, require_focus_controls=False)
    assert focus is not None and checklist is not None
    validate_gold(payload, gold)
    return {"id": "sample", "sha256": "test", "focus": focus, "checklist": checklist,
            "gold": gold, "exhaustive": True}


def row(aid, links):
    return {"atom_id": aid, "role": "technical", "role_reason": "проверено",
            "search_more": False, "links": links}


def link(rid, relation, tq, zq):
    return {"requirement_id": rid, "relation": relation,
            "tu_quote": tq, "znp_quote": zq, "confidence": 0.9,
            "reasoning": "fixture"}


def answer():
    return {"links": [
        row("znp-a", [link("tu-a", "conflicts", "50 Гц", "55 Гц"),
                      link("tu-a", "supports", "воздушное охлаждение", "воздушное охлаждение")]),
        row("znp-b", [link("tu-b", "supports", "два независимых ввода", "два независимых ввода")]),
    ]}


def plan_for(case, variants, *, repeat=1, http=100, tokens=10_000_000):
    return make_plan([case], variants, repeat, "deepseek-flash", 6000, 512000,
                     350000, http, tokens)


@pytest.mark.parametrize("variant", list(VARIANTS))
def test_variants_keep_same_original_evidence(case, variant):
    packet, _, _ = variant_packet(case, variant)
    restored = packet["ids"].decode(expand_records(json.loads(packet["encoded"])))
    assert restored == packet["payload"]
    comparable = copy.deepcopy(restored)
    for atom in comparable["znp_atoms"]:
        atom.pop("review_parts", None)
    original = case["focus"]["payload"]
    assert all(comparable["text_pool"][key] == value for key, value in original["text_pool"].items())
    if variant != "checklist":
        assert comparable["text_pool"] == original["text_pool"]
    comparable["text_pool"] = original["text_pool"]
    assert comparable == original
    assert "gold" not in packet["encoded"]


def test_full_answer_and_wrong_but_exact_quote(case):
    packet = case["focus"]
    good = score(packet, answer(), case["gold"], exhaustive=True)
    assert good["evidence_recall"] == 1
    assert good["exhaustive_gold_anchor_match_rate"] == 1
    bad = answer()
    bad["links"][0]["links"][0].update(tu_quote="воздушное охлаждение")
    result = score(packet, bad, case["gold"], exhaustive=True)
    assert result["candidate_relation_hits"] == 3
    assert result["exact_links"] == 3
    assert result["evidenced"] == 2
    assert result["missed_gold_ids"] == ["frequency"]


def test_outside_candidate_and_fabricated_quote(case):
    bad = answer()
    bad["links"][0]["links"].append(link("tu-b", "supports", "два независимых ввода", "55 Гц"))
    bad["links"][1]["links"][0]["tu_quote"] = "не существующая цитата"
    result = score(case["focus"], bad, case["gold"])
    assert result["proposed_links"] == 4
    assert result["allowed_links"] == 3
    assert result["exact_links"] == 2
    assert result["evidenced"] == 2
    assert result["exhaustive_gold_anchor_match_rate"] is None


def test_missing_duplicate_and_unknown_rows(case):
    bad = answer()
    bad["links"].extend([bad["links"][0], row("unknown", [])])
    result = score(case["focus"], bad, case["gold"])
    assert result["valid_rows"] == 1
    assert result["extra_or_invalid_rows"] == 3
    assert result["ignored_links_in_invalid_rows"] == 4
    assert result["evidenced"] == 1


def test_empty_gold_does_not_make_semantic_pass(case):
    result = score(case["focus"], answer(), [])
    assert result["evidence_recall"] is None
    assert result["unmatched_links"] == 3


@pytest.mark.parametrize("key,value", [
    ("atom_id", "missing"), ("requirement_id", "tu-b"),
    ("relation", "unknown"), ("tu_anchor", "invented"),
    ("znp_anchor", "invented"),
])
def test_bad_gold_rejected(case, key, value):
    gold = copy.deepcopy(case["gold"])
    gold[0][key] = value
    with pytest.raises(ValueError):
        validate_gold(case["focus"]["payload"], gold)


def test_manifest_verifies_input_hash_and_rejects_duplicate(case, tmp_path):
    payload = case["focus"]["payload"]
    request = tmp_path / "saved-request.json"
    request.write_text(json.dumps({"system_prompt": "legacy", "user_prompt": json.dumps(payload)}),
                       encoding="utf-8")
    manifest = tmp_path / "manifest.json"
    entry = {"id": "sample", "request": request.name, "clause": "7.1",
             "sha256": digest(request.read_bytes()), "expected": case["gold"]}
    manifest.write_text(json.dumps({"cases": [entry]}), encoding="utf-8")
    assert len(load_cases(manifest, 220000)) == 1
    manifest.write_text(json.dumps({"cases": [entry, {**entry, "id": "another"}]}), encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate input"):
        load_cases(manifest, 220000)
    manifest.write_text(json.dumps({"cases": [{**entry, "sha256": "wrong"}]}), encoding="utf-8")
    with pytest.raises(ValueError, match="SHA256"):
        load_cases(manifest, 220000)


def test_plan_is_repeatable_and_sensitive_to_gold_and_budget(case):
    first = plan_for(case, DEFAULT_VARIANTS, repeat=2)
    assert first == plan_for(case, DEFAULT_VARIANTS, repeat=2)
    assert len(first["jobs"]) == 16
    assert first["worst_http"] == 24
    assert first["approval_sha256"] != plan_for(case, DEFAULT_VARIANTS, repeat=2, http=101)["approval_sha256"]
    changed = {**case, "gold": case["gold"][:-1]}
    assert first["approval_sha256"] != plan_for(changed, DEFAULT_VARIANTS, repeat=2)["approval_sha256"]


@pytest.mark.parametrize("variant", list(VARIANTS))
def test_actual_first_body_matches_approved_plan(case, variant, tmp_path):
    plan = plan_for(case, [variant])
    packet, thinking, strategy = variant_packet(case, variant)
    aliases = packet["ids"]
    response = aliases.encode(answer())
    # No tools selected is a valid observation, not tool execution success.
    def handler(request):
        body = json.loads(request.content)
        assert body == initial_body(packet, "deepseek-flash", thinking, strategy, 6000)
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
            "message": {"role": "assistant", "content": json.dumps(response)}}],
            "usage": {"total_tokens": 10}})
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        bounded = BudgetHTTP(http, plan)
        bounded.start_job(tmp_path, plan["jobs"][0])
        cfg = Settings(_env_file=None, deepseek_api_key="test-key", deepseek_model="deepseek-flash",
                       deepseek_thinking=thinking, deepseek_max_tokens=6000)
        client = DeepSeekClient(config=cfg, http_client=bounded)
        trace = {}
        if strategy:
            decoded = run_tool_round(packet, client, context_bytes=512000, trace=trace,
                                     final_strategy=strategy)
            assert trace["requested_tool_calls"] == 0
        else:
            decoded = aliases.decode(json.loads(client.complete(system_prompt=packet["prompt"],
                                                                 user_prompt=packet["encoded"], json_mode=True)))
        assert decoded == answer()
        assert bounded.attempts == 1
        assert bounded.tokens == 10
        assert (tmp_path / "request-01.json").exists()
        assert "test-key" not in (tmp_path / "request-01.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("variant", ["tools-native", "tools-thinking", "tools-independent",
                                     "tools-thinking-independent"])
def test_real_dispatch_mock_and_two_final_protocols(case, variant, tmp_path):
    plan = plan_for(case, [variant])
    packet, thinking, strategy = variant_packet(case, variant)
    ids = packet["ids"].forward
    requests = []
    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            message = {"role": "assistant", "content": None, "reasoning_content": "provider-state",
                       "tool_calls": [{"id": "call-1", "type": "function",
                                       "function": {"name": "get_candidate_context",
                                                    "arguments": json.dumps({"atom_id": ids["znp-a"],
                                                                              "requirement_ids": [ids["tu-a"]]})}}]}
            return httpx.Response(200, json={"choices": [{"finish_reason": "tool_calls", "message": message}],
                                              "usage": {"total_tokens": 10}})
        if strategy == "native":
            assert body["tool_choice"] == "none"
            assert body["messages"][2]["reasoning_content"] == "provider-state"
            assert body["messages"][3]["tool_call_id"] == "call-1"
        else:
            assert "tools" not in body and "tool_choice" not in body
            assert len(body["messages"]) == 2
            assert "provider-state" not in wire(body)
            assert body["response_format"]["type"] == "json_object"
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
            "role": "assistant", "content": json.dumps(packet["ids"].encode(answer()))}}],
            "usage": {"total_tokens": 20}})
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        bounded = BudgetHTTP(http, plan)
        bounded.start_job(tmp_path, plan["jobs"][0])
        cfg = Settings(_env_file=None, deepseek_api_key="test-key", deepseek_model="deepseek-flash",
                       deepseek_thinking=thinking, deepseek_max_tokens=6000)
        trace = {}
        decoded = run_tool_round(packet, DeepSeekClient(config=cfg, http_client=bounded),
                                 context_bytes=512000, trace=trace, final_strategy=strategy)
        assert decoded == answer()
        assert trace["tool_reports"][0]["success"]
        assert bounded.attempts == 2
        assert bounded.tokens == 30
        assert (tmp_path / "response-02.json").exists()


@pytest.mark.parametrize("failure", ["mismatch", "budget", "connect", "http402", "unknown_usage"])
def test_budget_or_provider_failure_stops_next_send(case, tmp_path, failure):
    packet, thinking, strategy = variant_packet(case, "plain")
    body = initial_body(packet, "deepseek-flash", thinking, strategy, 6000)
    plan = plan_for(case, ["plain"], tokens=reservation(body) - 1 if failure == "budget" else 10_000_000)
    calls = []
    def handler(request):
        calls.append(request)
        if failure == "connect":
            raise httpx.ConnectError("fixture", request=request)
        if failure == "http402":
            return httpx.Response(402, json={"error": "balance"})
        return httpx.Response(200, json={"choices": []})
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        bounded = BudgetHTTP(http, plan)
        bounded.start_job(tmp_path, plan["jobs"][0])
        if failure == "mismatch":
            body = {**body, "max_tokens": 7}
        if failure in {"mismatch", "budget", "connect"}:
            with pytest.raises(DeepSeekAPIError):
                bounded.post("https://example.test", json=body)
        else:
            bounded.post("https://example.test", json=body)
        assert bounded.halt
        with pytest.raises(DeepSeekAPIError):
            bounded.post("https://example.test", json=body)
        assert len(calls) == (0 if failure in {"mismatch", "budget"} else 1)


def test_aggregation_keeps_failed_and_unrun_separate(case):
    plan = plan_for(case, ["plain", "thinking"], repeat=2)
    jobs = {(j["variant"], j["repeat"]): j for j in plan["jobs"]}
    scored = score(case["focus"], answer(), case["gold"])
    def row(variant, rep, ok):
        result = dict(scored) if ok else {}
        return {**result, "job": jobs[(variant, rep)],
                "status": "answered" if ok else "failed",
                "http_attempts": 1, "reported_tokens": 10, "seconds": 1,
                "usage": [{"total_tokens": 10}]}
    results = [row("plain", 1, True), row("thinking", 1, True), row("plain", 2, False)]
    report = aggregate(plan, results)
    assert report["paired_cases"] == [{"case": "sample", "repeat": 1}]
    assert report["all_jobs"]["plain"]["failed"] == 1
    assert report["all_jobs"]["thinking"]["not_run"] == 1
    assert report["all_jobs"]["plain"]["evidence_recall_answered"] == 1
    assert report["all_jobs"]["plain"]["evidence_coverage_planned"] == 0.5
    assert report["paired_answered"]["plain"]["planned"] == 1


def test_run_job_persists_raw_and_scored_results(case, tmp_path, monkeypatch):
    from scripts import benchmark_matching_suite as suite
    cfg = Settings(_env_file=None, deepseek_api_key="test-key", deepseek_model="deepseek-flash")
    monkeypatch.setattr(suite, "settings", cfg)
    plan = plan_for(case, ["plain"])
    packet, _, _ = variant_packet(case, "plain")
    def handler(request):
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
            "message": {"content": json.dumps(packet["ids"].encode(answer()))}}],
            "usage": {"total_tokens": 10, "prompt_tokens": 7, "completion_tokens": 3}})
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        bounded = BudgetHTTP(http, plan)
        result = run_job(case, plan["jobs"][0], plan, bounded, tmp_path / "job")
        assert result["status"] == "answered"
        assert result["evidenced"] == 3
        assert result["reported_tokens"] == 10
        assert "review_links" not in result
        assert len(json.loads((tmp_path / "job" / "summary.json").read_text(
            encoding="utf-8"))["review_links"]) == 3
        assert (tmp_path / "job" / "decoded_answer.json").exists()


def test_cli_dry_run_and_replay_are_offline(case, tmp_path, monkeypatch, capsys):
    import sys
    from scripts import benchmark_matching_suite as suite
    request = tmp_path / "input.json"
    request.write_text(json.dumps({"system_prompt": "legacy",
                                  "user_prompt": json.dumps(case["focus"]["payload"])}),
                       encoding="utf-8")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"cases": [{"id": "sample", "request": request.name,
        "clause": "7.1", "sha256": digest(request.read_bytes()), "expected": case["gold"]}]}),
        encoding="utf-8")
    def no_http(*args, **kwargs):
        pytest.fail("HTTP client constructed during offline mode")
    monkeypatch.setattr(suite.httpx, "Client", no_http)
    out = tmp_path / "dry"
    base = ["benchmark", "--manifest", str(manifest), "--out", str(out)]
    monkeypatch.setattr(sys, "argv", base + ["--variants", "plain",
                                           "--max-http", "1", "--max-total-tokens", "1000000"])
    suite.main()
    printed = json.loads(capsys.readouterr().out)
    assert not printed["executing"]
    assert printed["plan"]["worst_http"] == 1
    assert not out.exists()
    saved = tmp_path / "decoded.json"
    saved.write_text(json.dumps(answer()), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", base + ["--replay", f"sample={saved}"])
    suite.main()
    replay = json.loads((out / "replay.json").read_text(encoding="utf-8"))
    assert replay["http_attempts"] == 0
    assert replay["reports"][0]["evidence_recall"] == 1
