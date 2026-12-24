"""Verify real Langfuse authentication, export, and read-back without printing secrets.

Run from the repository root. --chat also runs one real Q1 request against the
configured models/database and persists its response, just like the API does.
"""

import argparse
import asyncio
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from datetime import datetime, timedelta, timezone

import httpx

from smart_money_agent.api import create_app
from smart_money_agent.observability import Audit, current_trace_id, observe
from smart_money_agent.settings import Settings


async def check(args):
    settings = Settings(_env_file=args.env_file)
    if not settings.langfuse_enabled:
        raise RuntimeError("LangfuseDisabled")
    if args.chat:
        if settings.model_mode != "live":
            raise RuntimeError("LiveModelRequired")
        app = create_app(settings)
        async with app.router.lifespan_context(app):
            audit = app.state.audit
            if audit.lf is None or not await asyncio.to_thread(audit.lf.auth_check):
                raise RuntimeError("LangfuseAuthenticationFailed")
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://127.0.0.1",
                headers={"x-api-key": next(iter(settings.api_keys))},
            ) as client:
                response = await client.post(
                    "/v1/chat",
                    json={
                        "request_id": str(uuid4()),
                        "session_id": str(uuid4()),
                        "message": "最近30天收益最好的5个高手是谁？",
                    },
                )
            body = response.json()
            trace_id = response.headers.get("x-trace-id")
            print(
                json.dumps(
                    {"http_status": response.status_code, "code": body["code"], "trace_id": trace_id},
                    ensure_ascii=False,
                )
            )
            if body["meta"]["trace_id"] != trace_id:
                raise RuntimeError("TraceCorrelationFailed")
        if body["code"] == "OK":
            required = {
                "smart_money.request",
                "llm.route",
                "llm.plan",
                "tool.rank_wallets",
                "response.persist",
                "request_completed",
                "langchain.jev_route",
                "schema.validate",
                "agent.step",
                "response.validate",
            }
        elif body["code"] == "DATA_STALE":
            # A freshness rejection is a real monitored failure, never bypass the data gate.
            required = {
                "smart_money.request",
                "llm.route",
                "request_failed",
                "snapshot.validate",
                "langchain.jev_route",
                "schema.validate",
            }
        else:
            raise RuntimeError("RealChatFailed")
    else:
        temporary_logs = TemporaryDirectory(prefix="smart-money-langfuse-check-")
        audit = Audit(None, settings.model_copy(update={"log_dir": temporary_logs.name}))
        await audit.start()
        try:
            if audit.lf is None or not await asyncio.to_thread(audit.lf.auth_check):
                raise RuntimeError("LangfuseAuthenticationFailed")
            if args.trace_id:
                trace_id = args.trace_id
            else:
                with audit.request():
                    trace_id = current_trace_id()
                    with observe("langfuse.connectivity_check", metadata={"source": "manual_check"}):
                        pass
        finally:
            await audit.close()
            temporary_logs.cleanup()
        required = (
            {"smart_money.request"}
            if args.trace_id
            else {"smart_money.request", "langfuse.connectivity_check"}
        )

    # flush alone is not proof of ingestion. Read the exact trace back from the server.
    await asyncio.to_thread(audit.lf.flush)
    names = set()
    for _ in range(15):
        result = await asyncio.to_thread(
            audit.lf.api.observations.get_many,
            trace_id=trace_id,
            fields="basic,model,usage,metrics",
            limit=100,
        )
        names = {item.name for item in result.data}
        if required <= names:
            summary = [
                {
                    "name": item.name,
                    "type": item.type,
                    "model": item.model,
                    "usage": item.usage_details,
                    "latency": item.latency,
                }
                for item in result.data
            ]
            print(
                json.dumps(
                    {"verified": True, "trace_id": trace_id, "observations": summary},
                    ensure_ascii=False,
                    default=str,
                )
            )
            print("Trace:", await asyncio.to_thread(audit.lf.get_trace_url, trace_id=trace_id))
            if args.metrics:
                from langfuse_metrics import build_queries

                if args.chat or args.trace_id:
                    for _ in range(15):
                        scores = await asyncio.to_thread(
                            audit.lf.api.scores_v3.get_many_v3, trace_id=trace_id, fields="subject", limit=10
                        )
                        if {"request_failed", "request_degraded"} <= {s.name for s in scores.data}:
                            print(
                                json.dumps(
                                    {
                                        "scores_verified": True,
                                        "scores": [{"name": s.name, "value": s.value} for s in scores.data],
                                    }
                                )
                            )
                            break
                        await asyncio.sleep(2)
                    else:
                        raise RuntimeError("LangfuseScoresReadbackIncomplete")

                end = datetime.now(timezone.utc)
                queries = build_queries(end - timedelta(hours=24), end, settings.environment)
                aggregates = {}
                for name, query in queries.items():
                    response = await asyncio.to_thread(audit.lf.api.metrics.metrics, query=json.dumps(query))
                    aggregates[name] = response.data
                print(json.dumps({"metrics_verified": True, "aggregates": aggregates}, ensure_ascii=False))
            return
        await asyncio.sleep(2)
    print(json.dumps({"verified": False, "trace_id": trace_id, "missing": sorted(required - names)}))
    raise RuntimeError("LangfuseReadbackIncomplete")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--env-file", type=Path, default=Path(__file__).resolve().parents[1] / "smart_money_agent/.env"
    )
    parser.add_argument("--chat", action="store_true")
    parser.add_argument("--trace-id", help="Read back an existing trace without making another model request")
    parser.add_argument("--metrics", action="store_true", help="Also verify read-only Metrics API aggregates")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    try:
        asyncio.run(check(args))
    except Exception as exc:
        print(json.dumps({"verified": False, "error_type": type(exc).__name__}))
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
