"""Publish saved, real API traces to Langfuse experiments. Never rerun a model."""

import argparse
import asyncio
from datetime import datetime
import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from smart_money_agent.rag_comparison import SCENARIOS, paired_report
from smart_money_agent.settings import Settings
from smart_money_agent.langfuse_v4 import make_context, publish_item


def score(client, trace_id, name, value, *, timestamp, observation_id=None, comment=None):
    client.create_score(
        trace_id=trace_id,
        observation_id=observation_id,
        name=name,
        value=value,
        data_type="BOOLEAN" if isinstance(value, bool) else "NUMERIC",
        score_id=str(uuid5(NAMESPACE_URL, f"smart-money-monitoring-v1:{trace_id}:{name}")),
        timestamp=timestamp,
        comment=comment,
    )


def ensure_dataset(client, name, metadata):
    try:
        return client.api.datasets.get(name)
    except Exception as exc:
        if getattr(exc, "status_code", None) != 404:
            raise
        try:
            return client.create_dataset(name=name, metadata=metadata)
        except Exception as race:
            if getattr(race, "status_code", None) != 409:
                raise
            return client.api.datasets.get(name)


def experiment_client(settings):
    from langfuse import Langfuse

    return Langfuse(
        public_key=settings.langfuse_public_key,
        secret_key=settings.langfuse_secret_key.get_secret_value(),
        base_url=settings.langfuse_host,
        environment=settings.environment,
        timeout=5,
    )


def prepare_case(settings, run, row, *, client=None):
    """Create only dataset metadata before the timed API call; no legacy link writes."""
    if not settings.langfuse_experiments_enabled or row["scenario"] not in SCENARIOS:
        return None
    client = client or experiment_client(settings)
    cfg = run["config_snapshot"]
    name = f"smart-money/{cfg['dataset_version']}-{run['dataset_hash'][:16]}"
    dataset = ensure_dataset(
        client, name, {"dataset_hash": run["dataset_hash"], "batch_id": str(run["batch_id"])}
    )
    item_id = str(uuid5(NAMESPACE_URL, f"{name}:{row['case_version_id']}"))
    client.create_dataset_item(
        dataset_name=name,
        id=item_id,
        input=row["test_case"]["turns"][0],
        expected_output=row["ground_truth"]["expected_response"],
        metadata={
            "case_id": row["case_id"],
            "case_version_id": str(row["case_version_id"]),
            "text_review": "pending",
        },
    )
    return make_context(
        dataset.id,
        item_id,
        run["run_key"],
        metadata={
            "comparison_group": cfg["group_key"],
            "rag_mode": cfg["mode"],
            "round": cfg["round"],
            "case_id": row["case_id"],
            "dataset_version": cfg["dataset_version"],
            "batch_id": str(run["batch_id"]),
            "model_mode": cfg["settings"]["model_mode"],
            "code_hash": cfg["settings"].get("code_hash"),
            "eval_run_id": str(run["run_id"]),
            "execution_mode": "native_v4_api",
        },
        expected_output=row["ground_truth"]["expected_response"],
        item_metadata={"case_id": row["case_id"]},
    )


def publish_interactive(client, settings, job, *, transport=None):
    """One manual request per experiment; no fabricated gold or automatic correctness score."""
    summary, body = job["summary"], job["body"]
    name = (
        f"smart-money/manual-{settings.langfuse_comparison_group}-{summary.get('batch_id') or 'no-snapshot'}"
    )
    dataset = ensure_dataset(
        client,
        name,
        {
            "comparison_group": settings.langfuse_comparison_group,
            "batch_id": summary.get("batch_id"),
            "gold_available": False,
        },
    )
    item_id = str(uuid5(NAMESPACE_URL, name + ":" + summary["input_fingerprint"]))
    client.create_dataset_item(
        dataset_name=name,
        id=item_id,
        input=job["input"],
        metadata={"input_fingerprint": summary["input_fingerprint"], "gold_available": False},
    )
    context = make_context(
        dataset.id,
        item_id,
        f"{settings.langfuse_comparison_group}:{settings.rag_mode}:{summary['request_id']}",
        metadata={
            "rag_mode": settings.rag_mode,
            "batch_id": summary.get("batch_id"),
            "model_mode": settings.model_mode,
            "input_fingerprint": summary["input_fingerprint"],
            "router_model_id": settings.router_model_id,
            "reasoner_model_id": settings.reasoner_model_id,
            "metric_version": (body.get("meta") or {}).get("metric_version"),
            "feature_version": (body.get("meta") or {}).get("feature_version"),
            "gold_available": False,
            "comparison_group": settings.langfuse_comparison_group,
            "code": body.get("code"),
            "execution_mode": "interactive_api",
        },
    )
    client.flush()
    return publish_item(
        settings, context, summary["trace_id"], summary["observation_id"], restore=True, transport=transport
    )


def publish_report(settings, report, *, client=None, transport=None, restore=False):
    """Best effort, repeatable links and scores; DB evaluation remains authoritative."""
    if not settings.langfuse_experiments_enabled:
        return {"status": "disabled", "linked_items": 0}
    if not (settings.langfuse_enabled and settings.langfuse_capture_content):
        return {"status": "failed", "error_type": "ContentCaptureRequired", "linked_items": 0}
    result = {
        "status": "pending_verification",
        "linked_items": 0,
        "expected_items": 0,
        "datasets": [],
        "runs": [],
        "errors": [],
    }
    linked = set()
    timestamps = {}
    try:
        if client is None:
            from langfuse import Langfuse

            client = Langfuse(
                public_key=settings.langfuse_public_key,
                secret_key=settings.langfuse_secret_key.get_secret_value(),
                base_url=settings.langfuse_host,
                environment=settings.environment,
                timeout=5,
            )
        for run in report["runs"]:
            cfg = run["config_snapshot"]
            manifest = {item["case_id"]: item for item in run.get("dataset_manifest", [])}
            name = f"smart-money/{cfg['dataset_version']}-{run['dataset_hash'][:16]}"
            run_name = run["run_key"]
            timestamp = datetime.fromisoformat(run["created_at"])
            for case in run["cases"]:
                row = manifest.get(case["case_id"])
                if not row or row["scenario"] not in SCENARIOS:
                    continue
                evaluation = case.get("evaluation") or {}
                if not evaluation.get("executed"):
                    continue  # Pending/interrupted-before-execution is not a measured experiment item.
                result["expected_items"] += 1
                monitoring = evaluation.get("monitoring") or {}
                timestamp = datetime.fromisoformat(monitoring.get("started_at") or run["created_at"])
                body = case.get("model_output") or {}
                # A replay's response may identify an old trace: prefer this HTTP call's root.
                trace_id = monitoring.get("trace_id") or (body.get("meta") or {}).get("trace_id")
                observation_id = monitoring.get("observation_id")
                try:
                    if not trace_id:
                        raise ValueError("NoRecordedTrace")
                    context = monitoring.get("experiment_v4")
                    if not context and not restore:
                        raise ValueError("V4ContextMissingUseRecoverTraces")
                    if not context:
                        context = prepare_case(settings, run, row, client=client)
                    if name not in result["datasets"]:
                        result["datasets"].append(name)
                    verified = publish_item(
                        settings, context, trace_id, observation_id, restore=restore, transport=transport
                    )
                    common = {"timestamp": timestamp, "observation_id": observation_id}
                    score(
                        client,
                        trace_id,
                        "structured_correct",
                        evaluation.get("observed_category") in {"TP", "TN"},
                        comment=json.dumps(
                            {
                                "observed_category": evaluation.get("observed_category"),
                                "forced_business_label": evaluation.get("category")
                                if evaluation.get("forced")
                                else None,
                                "mismatches": evaluation.get("mismatches"),
                                "text_review": "pending",
                            },
                            ensure_ascii=False,
                        ),
                        **common,
                    )
                    for key in (
                        "request_ms",
                        "client_elapsed_ms",
                        "retrieval_ms",
                        "sql_ms",
                        "llm_ms",
                        "retry_attempts",
                    ):
                        if monitoring.get(key) is not None:
                            score(client, trace_id, key, monitoring[key], **common)
                    if monitoring.get("telemetry_available"):
                        score(
                            client,
                            trace_id,
                            "usage_complete",
                            bool(monitoring.get("usage_complete")),
                            **common,
                        )
                        score(
                            client,
                            trace_id,
                            "runtime_error_events",
                            len(monitoring.get("errors", [])),
                            **common,
                        )
                    # Scores are diagnostic subtotals, not generation usage or additional billable tokens.
                    for key, value in (monitoring.get("tokens") or {}).items():
                        if value is not None:
                            score(client, trace_id, "known_" + key + "_tokens", value, **common)
                    linked.add((cfg["round"], case["case_id"], cfg["mode"]))
                    timestamps[(cfg["round"], case["case_id"], cfg["mode"])] = timestamp
                    result["linked_items"] += 1
                    result.setdefault("verified_items", []).append(
                        {"case_id": case["case_id"], "trace_id": trace_id, **verified}
                    )
                except Exception as exc:
                    result["errors"].append(
                        {
                            "run": run_name,
                            "case_id": case["case_id"],
                            "error_type": type(exc).__name__,
                            "reason": str(exc)
                            if type(exc) is ValueError
                            and str(exc)
                            in {
                                "NoRecordedTrace",
                                "V4ContextMissingUseRecoverTraces",
                                "TraceNotYetVisible",
                                "ExperimentItemReadbackIncomplete",
                                "IncompleteTraceParentGraph",
                                "MissingOrDuplicateRootObservations",
                                "IncompleteObservation",
                                "PartialObservationIngestion",
                            }
                            else None,
                        }
                    )
            result["runs"].append(
                {"name": run_name, "dataset": name, "rag_mode": cfg["mode"], "round": cfg["round"]}
            )
        for pair in paired_report(report)["pairs"]:
            key = (pair["round"], pair["case_id"], "optimized")
            if (
                not pair["comparison_available"]
                or key not in linked
                or (key[0], key[1], "baseline") not in linked
            ):
                continue
            branch = pair["optimized"]
            try:
                for name, field in (
                    ("baseline_consistency", "structured_equal"),
                    ("wallet_set_consistency", "wallet_set_equal"),
                    ("wallet_order_consistency", "order_equal"),
                    ("common_wallet_metrics_consistency", "metrics_equal_on_common_wallets"),
                ):
                    if pair.get(field) is not None:
                        score(
                            client,
                            branch["trace_id"],
                            name,
                            pair[field],
                            timestamp=timestamps[key],
                            observation_id=branch.get("observation_id"),
                            comment=json.dumps(
                                {
                                    "baseline_trace_id": pair["baseline"].get("trace_id"),
                                    "differences": pair["differences"],
                                    "note": "Consistency is not correctness",
                                },
                                ensure_ascii=False,
                            ),
                        )
            except Exception as exc:
                result["errors"].append({"case_id": pair["case_id"], "error_type": type(exc).__name__})
        from smart_money_agent.repeat_dashboard import publish_scores

        result["repeat_scores"] = publish_scores(client, report, linked)
        client.flush()
    except Exception as exc:
        result["errors"].append({"error_type": type(exc).__name__})
    if result["errors"]:
        result["status"] = "incomplete"
    elif result["expected_items"] == 0:
        result["status"] = "not_applicable"
    else:
        result["status"] = "verified"
    # Success requires a v4 experiment-item read, never a legacy compatibility response.
    return result


def main():
    parser = argparse.ArgumentParser(description="补传已落库的 RAG 实验到 Langfuse，不重新调用模型")
    parser.add_argument("--run-key", required=True)
    parser.add_argument("--env-file", type=Path, default=Path("smart_money_agent/.env"))
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--report-file", type=Path, help="restore an existing report without a database connection"
    )
    parser.add_argument(
        "--recover-traces",
        action="store_true",
        help="restore original observations with v4 attributes, preserving IDs and times",
    )
    args = parser.parse_args()

    async def run():
        from smart_money_agent import dataset_cli as ds, experiment_cli as ex

        settings = Settings(_env_file=args.env_file)
        report = (
            json.loads(args.report_file.read_text())
            if args.report_file
            else await ex.report(ds.resolve_dsn(args.env_file), group_key=args.run_key)
        )
        if any(run["config_snapshot"]["group_key"] != args.run_key for run in report["runs"]):
            raise ValueError("ReportGroupMismatch")
        return await asyncio.to_thread(publish_report, settings, report, restore=args.recover_traces)

    try:
        result = asyncio.run(run())
        if args.output:
            args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result["status"] in {"verified", "not_applicable"} else 2
    except Exception as exc:
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
