"""Read-only server aggregates: request latency, tokens, bottlenecks and failure rates."""

import argparse
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path

from langfuse import Langfuse
from smart_money_agent.settings import Settings


def build_queries(start, end, environment):
    base = {
        "view": "observations",
        "fromTimestamp": start.isoformat(),
        "toTimestamp": end.isoformat(),
        "filters": [{"column": "environment", "operator": "=", "type": "string", "value": environment}],
    }

    def query(metrics, dimensions=(), filters=(), view="observations"):
        return {
            **base,
            "view": view,
            "metrics": metrics,
            "dimensions": [{"field": field} for field in dimensions],
            "filters": [*base["filters"], *filters],
            "config": {"row_limit": 1000},
        }

    def equal(column, value):
        return {"column": column, "operator": "=", "type": "string", "value": value}

    latency = [
        {"measure": "count", "aggregation": "count"},
        {"measure": "latency", "aggregation": "avg"},
        {"measure": "latency", "aggregation": "p95"},
    ]
    trace = equal("traceName", "smart_money.request")
    return {
        "requests_latency_ms": query(latency, filters=[equal("name", "smart_money.request")]),
        "steps_latency_ms": query(latency, dimensions=["name"], filters=[trace]),
        "model_usage_cost_usd": query(
            [
                {"measure": measure, "aggregation": "sum"}
                for measure in ("inputTokens", "outputTokens", "totalTokens", "totalCost")
            ],
            dimensions=["providedModelName", "name"],
            filters=[trace, equal("type", "GENERATION")],
        ),
        "request_outcome_rates": query(
            [{"measure": "value", "aggregation": "avg"}, {"measure": "count", "aggregation": "count"}],
            dimensions=["name"],
            filters=[
                equal("observationName", "smart_money.request"),
                {
                    "column": "name",
                    "operator": "any of",
                    "type": "stringOptions",
                    "value": ["request_failed", "request_degraded"],
                },
            ],
            view="scores-boolean",
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hours", type=int, default=24, choices=range(1, 169), metavar="1..168")
    parser.add_argument(
        "--env-file", type=Path, default=Path(__file__).resolve().parents[1] / "smart_money_agent/.env"
    )
    parser.add_argument("--print-queries", action="store_true", help="Show queries without network access")
    parser.add_argument("--trace-id", help="Also inspect the outcome scores attached to this trace")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    stage = "configuration"
    try:
        settings = Settings(_env_file=args.env_file)
        end = datetime.now(timezone.utc)
        queries = build_queries(end - timedelta(hours=args.hours), end, settings.environment)
        if args.print_queries:
            print(json.dumps(queries, ensure_ascii=False, indent=2))
            return
        client = Langfuse(
            public_key=settings.langfuse_public_key,
            secret_key=settings.langfuse_secret_key.get_secret_value(),
            base_url=settings.langfuse_host,
            timeout=10,
        )
        result = {}
        for name, query in queries.items():
            stage = name
            result[name] = client.api.metrics.metrics(query=json.dumps(query)).data
        if args.trace_id:
            stage = "trace_outcome_scores"
            scores = client.api.scores_v3.get_many_v3(trace_id=args.trace_id, fields="subject", limit=10)
            result["trace_outcome_scores"] = [
                {"name": item.name, "value": item.value, "subject": item.subject} for item in scores.data
            ]
        print(
            json.dumps(
                {
                    "environment": settings.environment,
                    "hours": args.hours,
                    "metrics": result,
                    "notes": [
                        "Latency is milliseconds; boolean averages are rates from 0 to 1.",
                        "Missing provider usage is unknown; missing prices do not imply free calls.",
                        "Scores cover instrumented requests only; historical requests are not backfilled.",
                        "Nested step latencies must not be added to obtain request latency.",
                    ],
                },
                ensure_ascii=False,
                indent=2,
                default=str,
            )
        )
    except Exception as exc:
        print(
            json.dumps(
                {
                    "error_type": type(exc).__name__,
                    "stage": stage,
                    "http_status": getattr(exc, "status_code", None),
                }
            )
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
