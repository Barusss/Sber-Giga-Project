from scripts.benchmark_token_savings import compare, summarize


def run(tokens, *, missing=False):
    events = []
    for i, count in enumerate(tokens):
        base = {"call_id": str(i), "phase": "matching"}
        events.extend([{**base, "event": "provider.request.start"},
                       {**base, "event": "provider.http.attempt"},
                       {**base, "event": "provider.http.response", "status_code": 200,
                        "elapsed_ms": 100 + i * 100}])
        if not missing or i != 0:
            events.append({**base, "event": "provider.response.parsed",
                           "total_tokens": count, "prompt_tokens": count - 10,
                           "completion_tokens": 10, "prompt_cache_hit_tokens": 0,
                           "prompt_cache_miss_tokens": count - 10})
            events.append({**base, "event": "provider.response.accepted"})
    events.append({"event": "checkpoint.replay", "phase": "matching"})
    return events


def test_comparison_keeps_replays_out_of_paid_usage_and_reports_latency():
    result = compare(run([100, 100]), run([100]))
    assert result["delta_pct"]["total"]["total_tokens"] == -50
    assert result["before"]["total"]["checkpoint_replays"] == 1
    assert result["before"]["total"]["latency_p95_ms"] == 200
    assert result["before"]["total"]["latency_p50_ms"] == 100
    assert result["after"]["total"]["http_attempts"] == 1


def test_missing_usage_is_not_zero_cost():
    result = summarize(run([100, 100], missing=True))["total"]
    assert result["total_tokens"] is None
    assert result["total_tokens_reported"] == 100
    assert result["usage_reported_requests"] == 1
