"""Paired RAG diagnostics. No gold answers or business ranking rules are changed."""

from statistics import median

SCENARIOS = {
    "similar_short",
    "similar_long",
    "similar_steady",
    "diverse_wallets",
    "similar_multi_view",
    "similar_per_metric",
    "max_diverse_wallets",
}
METRICS = ("pnl_sol", "roi", "win_rate", "trade_count")
ITEM_FIELDS = (
    "wallet_address",
    "rank",
    "pnl_rank",
    *METRICS,
    "similarity",
    "cosine_distance",
    "matched_views",
    "matched_metrics",
    "metric_differences",
    "view_matches",
)


def projection(body):
    """Only business fields: exclude text, generated evidence IDs, scores and mode diagnostics."""
    if (
        not isinstance(body, dict)
        or body.get("status") not in {"ok", "partial", "no_data"}
        or body.get("scenario") not in SCENARIOS
    ):
        return None
    data, meta = body.get("data") or {}, body.get("meta") or {}

    def item(value):
        result = {key: value[key] for key in ITEM_FIELDS if key in value}
        for key in ("matched_views", "matched_metrics"):
            if key in result:
                result[key] = sorted(result[key])
        return result

    result = {
        "scenario": body.get("scenario"),
        "kind": data.get("kind"),
        "window_days": meta.get("window_days"),
        "requested_count": meta.get("requested_count"),
        "per_metric_limit": meta.get("per_metric_limit"),
        "target": item(data["target"]) if data.get("target") else None,
        "items": [item(value) for value in data.get("items", [])],
    }
    if body.get("scenario") == "max_diverse_wallets":
        diagnostic = meta.get("comparison_diagnostics") or {}
        result["diversity_objective"] = {
            key: diagnostic.get(key) for key in ("min_pair_distance", "mean_pair_distance")
        }
    return result


def measurement(body, status, elapsed_ms, records=(), *, error=None, trace_url=None):
    record = records[-1] if records else {}
    steps = record.get("steps") or []
    errors = [step for step in steps if step.get("error")]
    if error or status >= 400 or (body or {}).get("status") in {"error", "partial"}:
        errors = [
            *errors,
            {
                "name": "response",
                "code": error or (body or {}).get("code"),
                "http_status": status,
                "details": (body or {}).get("error"),
            },
        ]
    return {
        "http_status": status,
        "client_elapsed_ms": round(elapsed_ms, 3),
        "request_ms": record.get("duration_ms"),
        **{
            key: round(sum(step["duration_ms"] for step in steps if predicate(step)), 3) if records else None
            for key, predicate in {
                "retrieval_ms": lambda s: s["type"] == "retriever",
                "sql_ms": lambda s: s["name"] == "database.execute",
                "llm_ms": lambda s: s["type"] == "generation",
            }.items()
        },
        "tokens": record.get("tokens", {"input": None, "output": None, "total": None}),
        "usage_complete": record.get("usage_complete", False),
        "model_attempts": record.get("model_attempts"),
        "retry_attempts": sum(s.get("attempt", 0) > 0 for s in steps if s["type"] == "generation")
        if records
        else None,
        "errors": errors,
        "steps": steps,
        "trace_id": record.get("trace_id") or ((body or {}).get("meta") or {}).get("trace_id"),
        "trace_url": trace_url,
        "response": body,
        "telemetry_available": bool(records),
    }


def pair(baseline, optimized, *, case_id=None, question=None, round_number=1, compatible=True):
    from smart_money_agent.experiment_cli import compare, numeric_equal

    a, b = projection(baseline.get("response")), projection(optimized.get("response"))
    ready = a is not None and b is not None
    differences = sorted(set(compare(a, b) + compare(b, a))) if ready else []
    wallets = []
    if ready:
        wallets = [[i["wallet_address"] for i in value["items"]] for value in (a, b)]
    equal_metrics = None
    if ready:
        maps = [{i["wallet_address"]: i for i in value["items"]} for value in (a, b)]
        common = set(maps[0]) & set(maps[1])
        equal_metrics = (
            all(numeric_equal(maps[0][w].get(k), maps[1][w].get(k)) for w in common for k in METRICS)
            if common
            else None
        )
    return {
        "case_id": case_id,
        "question": question,
        "round": round_number,
        "compatible": compatible,
        "comparison_available": ready and compatible,
        "structured_equal": not differences if ready and compatible else None,
        "wallet_set_equal": set(wallets[0]) == set(wallets[1]) if ready and compatible else None,
        "order_equal": wallets[0] == wallets[1] if ready and compatible else None,
        "metrics_equal_on_common_wallets": equal_metrics if compatible else None,
        "differences": differences,
        "request_ms_saved": round(baseline["request_ms"] - optimized["request_ms"], 3)
        if compatible and baseline.get("request_ms") is not None and optimized.get("request_ms") is not None
        else None,
        "baseline": baseline,
        "optimized": optimized,
    }


def paired_report(report):
    """Match by round + case, never zip different questions or discard missing modes."""
    slots = {}
    for run in report["runs"]:
        cfg = run["config_snapshot"]
        manifest = {item["case_id"]: item for item in run.get("dataset_manifest", [])}
        for case in run["cases"]:
            key = (cfg["round"], case["case_id"])
            evaluation = case.get("evaluation") or {}
            output = case.get("model_output")
            scenario = manifest.get(case["case_id"], {}).get("scenario") or (output or {}).get("scenario")
            if scenario not in SCENARIOS:
                continue
            value = dict(
                evaluation.get("monitoring")
                or measurement(output, evaluation.get("http_status", 0), evaluation.get("elapsed_ms", 0))
            )
            value["response"] = output
            value["grade"] = evaluation.get("category")
            value["grade_mismatches"] = evaluation.get("mismatches")
            value["run_status"] = run["status"]
            slots.setdefault(key, {})[cfg["mode"]] = value
    pairs = []
    for (number, qid), modes in sorted(slots.items(), key=lambda v: (v[0][0], int(v[0][1][1:]))):
        if set(modes) == {"baseline", "optimized"}:
            pairs.append(
                pair(
                    modes["baseline"],
                    modes["optimized"],
                    case_id=qid,
                    round_number=number,
                    compatible=report["compatible"],
                )
            )
        else:
            pairs.append(
                {
                    "case_id": qid,
                    "round": number,
                    "comparison_available": False,
                    "structured_equal": None,
                    **modes,
                }
            )
    return {
        "pairs": pairs,
        "by_mode": {
            mode: {"measured_requests": len(values), "median_request_ms": median(values) if values else None}
            for mode in ("baseline", "optimized")
            for values in [
                [p[mode]["request_ms"] for p in pairs if mode in p and p[mode].get("request_ms") is not None]
            ]
        },
    }
