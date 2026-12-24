"""Check aggregation boundaries: root requests, actual generations and one outcome per request."""

from datetime import datetime, timedelta, timezone

from deploy.langfuse_metrics import build_queries


def test_queries_separate_request_latency_tokens_and_boolean_rate_denominators():
    end = datetime(2026, 11, 10, tzinfo=timezone.utc)
    queries = build_queries(end - timedelta(hours=1), end, "dev")
    requests = queries["requests_latency_ms"]
    assert {"column": "name", "operator": "=", "type": "string", "value": "smart_money.request"} in requests[
        "filters"
    ]
    assert {"measure": "latency", "aggregation": "avg"} in requests["metrics"]
    usage = queries["model_usage_cost_usd"]
    assert {"column": "type", "operator": "=", "type": "string", "value": "GENERATION"} in usage["filters"]
    outcomes = queries["request_outcome_rates"]
    assert outcomes["view"] == "scores-boolean"
    assert {"measure": "value", "aggregation": "avg"} in outcomes["metrics"]
    assert all(f["column"] != "booleanValue" for f in outcomes["filters"])
    assert all(q["fromTimestamp"] == (end - timedelta(hours=1)).isoformat() for q in queries.values())
