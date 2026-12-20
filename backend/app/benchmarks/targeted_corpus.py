"""Structural and grounding validation for the expanded synthetic benchmark."""
from collections import Counter


def validate_corpus(data):
    # Import locally to avoid a module-level cycle.
    from .targeted import fixture, disclosed_candidates, score_answer, _signature
    import json

    def require(condition, message):
        if not condition:
            raise ValueError(f"invalid targeted-v3 corpus: {message}")

    require(data.get("dataset_id") == "targeted-v3", "dataset_id")
    require(isinstance(data.get("cases"), list) and data["cases"], "empty cases")
    ids, families = set(), {}
    for case in data["cases"]:
        cid = case["id"]
        require(cid not in ids, f"{cid}: duplicate id")
        ids.add(cid)
        require(case["split"] in ("development", "evaluation"), f"{cid}: split")
        require(families.setdefault(case["family"], case["split"]) == case["split"],
                f"{cid}: family leakage across splits")
        sources = {r["atom_id"]: r["text"] for r in case["sources"]}
        require(len(sources) == len(case["sources"]) and all(sources.values()), f"{cid}: sources")
        require(0 < case["initial_count"] <= len(sources), f"{cid}: initial_count")
        answers, plans = case["expected_answers"], case["acceptable_plans"]
        require(bool(answers) and bool(plans), f"{cid}: missing gold")
        require(len({len(plan) for plan in plans}) == 1, f"{cid}: unequal alternative budgets")
        for gold in answers:
            require(gold["relation"] in ("supports", "conflicts", "partial", "needs_review", "no_link"),
                    f"{cid}: relation")
            require(bool(gold["disclose"]) and set(gold["disclose"]) <= sources.keys(),
                    f"{cid}: disclosure")
            if gold["relation"] in ("no_link", "needs_review"):
                require(gold["atom_id"] is None and gold["quote"] == "", f"{cid}: null answer")
            else:
                require(gold["atom_id"] in gold["disclose"] and bool(gold["quote"])
                        and gold["quote"] in sources[gold["atom_id"]], f"{cid}: literal gold")
        reachable = set()
        plan_signatures = set()
        for plan in plans:
            require(len(plan) <= 12, f"{cid}: tool budget")
            signatures = [_signature(c["name"], c["arguments"]) for c in plan]
            signature_set = frozenset(signatures)
            require(len(signature_set) == len(signatures) and signature_set not in plan_signatures,
                    f"{cid}: duplicate call or plan")
            plan_signatures.add(signature_set)
            dispatcher, packet, literal = fixture(case)
            reports = []
            for call in plan:
                name, args = call["name"], call["arguments"]
                require(name in ("search_claim_evidence", "get_candidate_context", "verify_params"),
                        f"{cid}: unknown tool")
                result = dispatcher.execute(name, json.dumps(args))
                require("error" not in result, f"{cid}: invalid tool scope: {result}")
                if name == "search_claim_evidence":
                    require(bool(result["candidates"]), f"{cid}: empty search")
                reports.append({"name": name, "success": True, "result": result})
            possible = {i for i, gold in enumerate(answers)
                        if score_answer(case, literal, packet, reports, gold)}
            require(bool(possible), f"{cid}: plan cannot disclose a gold answer")
            reachable |= possible
        require(reachable == set(range(len(answers))), f"{cid}: unreachable answer")
        require(bool(case.get("gold_reason")), f"{cid}: missing rationale")


def numerical_diagnostics(results):
    """Tool execution correctness is not the same as a correct numerical finding."""
    expected = {"supports": "match", "conflicts": "mismatch", "needs_review": "unknown"}
    checks = []
    for case in results:
        for report in case["tool_reports"]:
            if report["name"] != "verify_params" or not report["correct"]:
                continue
            relation = case["expected_relation"]
            if relation not in expected:
                continue
            status = report["result"]["analysis"].get("comparison_status")
            checks.append({"case_id": case["case_id"], "repeat": case["repeat"],
                           "origin": report["origin"], "expected": expected[relation],
                           "actual": status, "agreement": status == expected[relation]})
    return {"checked": len(checks), "agreed": sum(c["agreement"] for c in checks),
            "status_counts": dict(Counter(c["actual"] for c in checks)),
            "disagreements": [c for c in checks if not c["agreement"]]}
