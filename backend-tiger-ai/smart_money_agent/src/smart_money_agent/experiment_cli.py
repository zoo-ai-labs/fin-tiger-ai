"""Frozen thirteen-question experiments: explicit setup/freeze, plan, execute and report."""

import argparse
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
from time import monotonic
from uuid import uuid4

import httpx
import psycopg
from psycopg.types.json import Jsonb

from smart_money_agent import dataset_cli as ds
from smart_money_agent.eval_config import evidence
from smart_money_agent.settings import Settings
from smart_money_agent.observability import capture_telemetry
from smart_money_agent.rag_comparison import measurement
from smart_money_agent.langfuse_v4 import experiment_context
from smart_money_agent.langfuse_comparison import prepare_case

POLICY = "thirteen-question-business-count-v2"
FORCED = {"Q7": "TP", "Q13": "FN"}
FORCED_SCENARIOS = {"metric_definitions": "TP", "unknown": "FN"}
FOUR = ("pnl_sol", "roi", "win_rate", "trade_count")
NUMERIC = {
    *FOUR,
    "similarity",
    "cosine_distance",
    "roi_percent",
    "win_rate_percent",
    "data_coverage",
    "value",
    "min_pair_distance",
    "mean_pair_distance",
}
IGNORE = {
    "explorer_url",
    "evidence_id",
    "message",
    "analysis",
    "style_description",
    "selection_score",
    "meaning",
}


async def setup(dsn):
    async with await ds.connect(dsn) as conn:
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('smart_money:eval_setup',0))")
            await conn.execute(ds.sql_text("evaluation_control.sql"))
    return {"operation": "setup", "schema": "smart_money", "migration": "evaluation-control-v1"}


async def freeze(dsn, enabled=True):
    async with await ds.connect(dsn) as conn:
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('smart_money:etl_publish',0))")
            snap = await ds.snapshot(conn) if enabled else None
            await conn.execute(
                "UPDATE smart_money.eval_freeze SET enabled=%s,batch_id=%s,updated_at=now() WHERE singleton",
                (enabled, snap["batch_text"] if snap else None),
            )
            return await freeze_status(conn)


async def freeze_status(conn):
    rows = await ds.select(
        conn, "SELECT enabled,batch_id::text,updated_at::text FROM smart_money.eval_freeze WHERE singleton"
    )
    if not rows:
        raise ValueError("Evaluation control is missing; run setup as product owner first")
    return rows[0]


def question_ids(value):
    if value == "all":
        return [f"Q{i}" for i in range(1, 14)]
    parts = [s.strip().upper() for s in value.split(",")]
    parts = ["Q" + p if p.isdigit() else p for p in parts]
    if (
        not parts
        or len(parts) != len(set(parts))
        or any(p not in {f"Q{i}" for i in range(1, 14)} for p in parts)
    ):
        raise ValueError("questions must be all or unique IDs such as Q1,Q3 (1,3 also accepted)")
    return sorted(parts, key=lambda q: int(q[1:]))


async def preflight(dsn, version, settings):
    report = await ds.validate(
        dsn, version, require_fresh=settings.snapshot_freshness_check_enabled,
        max_age_hours=settings.data_max_age_hours,
    )
    if not report["automatic_valid"]:
        names = [c["name"] for c in report["checks"] if not c["passed"]]
        raise ValueError("Dataset preflight failed: " + ",".join(names))
    dataset = await ds.export(dsn, version)
    async with await ds.connect(dsn) as conn:
        control = await freeze_status(conn)
    if not control["enabled"] or control["batch_id"] != dataset["batch_id"]:
        raise ValueError("Freeze the active source before planning or executing this dataset")
    if settings.minimum_closes != dataset["cases"][0]["ground_truth"]["builder_config"]["minimum_closes"]:
        raise ValueError("minimum_closes differs from the SQL gold configuration")
    return dataset


def mode_settings(settings, mode):
    # Re-validate: model_copy alone bypasses the authoritative RAG boolean validator.
    return Settings.model_validate(
        {**settings.model_dump(), "rag_mode": mode, "rag_optimization_enabled": mode == "optimized"}
    )


async def plan(
    dsn, version, settings, *, run_key, mode="both", rounds=1, questions="all", transport="in-process"
):
    if mode not in {"baseline", "optimized", "both"} or not 1 <= rounds <= 100:
        raise ValueError("mode must be baseline/optimized/both and rounds must be 1..100")
    if not run_key.strip() or len(run_key) > 120:
        raise ValueError("run-key must contain 1..120 characters")
    ids = question_ids(questions)
    dataset = await preflight(dsn, version, settings)
    selected = [r for r in dataset["cases"] if r["case_id"] in ids]
    modes = ["baseline", "optimized"] if mode == "both" else [mode]
    runs = []
    async with await ds.connect(dsn) as conn:
        async with conn.transaction():
            for number in range(1, rounds + 1):
                baseline = None
                for current in modes:
                    run_id = str(uuid4())
                    key = f"{run_key}:{current}:{number}"
                    config = {
                        "policy": POLICY,
                        "group_key": run_key,
                        "round": number,
                        "mode": current,
                        "questions": ids,
                        "forced_labels": FORCED,
                        "cosine_tolerance": "1e-9",
                        "settings": evidence(mode_settings(settings, current)),
                        "transport": transport,
                        "dataset_version": version,
                    }
                    await conn.execute(
                        "INSERT INTO smart_money.eval_runs "
                        "(run_id,run_key,batch_id,dataset_manifest,config_snapshot,dataset_hash,config_hash,compare_to_run_id,status) "
                        "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'planned')",
                        (
                            run_id,
                            key,
                            dataset["batch_id"],
                            Jsonb(selected),
                            Jsonb(config),
                            ds.digest(dataset["cases"]),
                            ds.digest(config),
                            baseline,
                        ),
                    )
                    for row in selected:
                        await conn.execute(
                            "INSERT INTO smart_money.eval_results(result_id,run_id,case_version_id,status) "
                            "VALUES(%s,%s,%s,'pending')",
                            (uuid4(), run_id, row["case_version_id"]),
                        )
                    runs.append(
                        {"run_id": run_id, "run_key": key, "mode": current, "round": number, "questions": ids}
                    )
                    if current == "baseline":
                        baseline = run_id
    return {
        "group_key": run_key,
        "dataset_hash": dataset["dataset_hash"],
        "batch_id": dataset["batch_id"],
        "runs": runs,
    }


def numeric_equal(actual, expected, tolerance=Decimal(0)):
    if actual is None or expected is None:
        return actual is expected
    if isinstance(actual, bool) or isinstance(expected, bool):
        return False
    try:
        a, b = Decimal(str(actual)), Decimal(str(expected))
        return a.is_finite() and b.is_finite() and abs(a - b) <= tolerance
    except (InvalidOperation, ValueError, TypeError):
        return False


def compare(actual, expected, path="", mismatches=None):
    out = [] if mismatches is None else mismatches
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            out.append(path + ":object_missing")
            return out
        for key, value in expected.items():
            if key in IGNORE or (key == "win_rate_percent" and value is None):
                continue
            at = path + "." + key
            if key not in actual:
                out.append(at + ":missing")
            elif key in NUMERIC:
                tol = Decimal("1e-9") if key in {"similarity", "cosine_distance", "min_pair_distance", "mean_pair_distance"} else Decimal(0)
                if not numeric_equal(actual[key], value, tol):
                    out.append(at + ":value")
            else:
                compare(actual[key], value, at, out)
    elif isinstance(expected, list):
        if not isinstance(actual, list) or len(actual) != len(expected):
            out.append(path + ":count")
        else:
            for i, (a, b) in enumerate(zip(actual, expected)):
                compare(a, b, f"{path}[{i}]", out)
    elif actual != expected:
        out.append(path + ":value")
    return out


def grade(row, output, *, http_status=200, error=None, mode="baseline"):
    truth, qid = row["ground_truth"], row["case_id"]
    gold = truth["expected_response"]
    mismatches = []
    if error or http_status >= 400 or not isinstance(output, dict):
        observed = "FN"
        mismatches.append("response:transport_or_execution_error")
    elif row["scenario"] == "unknown":
        observed = (
            "TN"
            if (
                output.get("status") == "unknown"
                and output.get("code") == "UNKNOWN_INTENT"
                and output.get("data") is None
            )
            else "FP"
        )
    elif output.get("status") == "error" or output.get("data") is None:
        observed = "FN"
        mismatches.append("response:no_structured_answer")
    elif (
        isinstance(output.get("data"), dict)
        and output["data"].get("items") == []
        and gold.get("data", {}).get("items")
    ):
        observed = "FN"
        mismatches.append("data.items:unexpected_empty")
    else:
        # Text-generation degradation can still have correct SQL facts; text is reviewed separately.
        acceptable = (
            output.get("status") in {"ok", "partial"}
            if gold["status"] == "ok"
            else output.get("status") == gold["status"]
        )
        if not acceptable:
            mismatches.append("status:value")
        if output.get("code") != gold["code"] and output.get("status") != "partial":
            mismatches.append("code:value")
        for key in ("scenario", "intent"):
            compare(output.get(key), gold.get(key), key, mismatches)
        meta = output.get("meta") if isinstance(output.get("meta"), dict) else {}
        for key in ("batch_id", "window_days", "requested_count"):
            compare(meta.get(key), gold.get("meta", {}).get(key), "meta." + key, mismatches)
        if row["scenario"] in {"similar_short", "similar_long", "diverse_wallets", "similar_multi_view", "similar_per_metric", "max_diverse_wallets"} and meta.get("rag_mode") != mode:
            mismatches.append("meta.rag_mode:value")
        if row["scenario"] == "max_diverse_wallets" and gold["status"] == "ok":
            diagnostic = meta.get("comparison_diagnostics") or {}
            for key in ("min_pair_distance", "mean_pair_distance"):
                expected_distance = truth["constraints"].get(key)
                if key not in diagnostic or not numeric_equal(diagnostic[key], expected_distance, Decimal("1e-9")):
                    mismatches.append("meta.comparison_diagnostics." + key + ":value")
        if qid == "Q9":
            compare(meta.get("per_metric_limit"), gold.get("meta", {}).get("per_metric_limit"),
                    "meta.per_metric_limit", mismatches)
        if qid == "Q6" and truth.get("constraints", {}).get("reference_selection") == "profit_order_example_not_unique_gold":
            data = output.get("data")
            items = data.get("items") if isinstance(data, dict) else None
            constraints = truth["constraints"]
            pool = {i["wallet_address"]: i for i in constraints["original_top20"]}
            available = set(constraints["available_wallets"])
            if not isinstance(data, dict) or data.get("kind") != "diverse_wallets":
                mismatches.append("data.kind:value")
            if not isinstance(items, list) or not 1 <= len(items) <= constraints["max_representatives"]:
                mismatches.append("data.items:count")
            else:
                seen = set()
                for rank, item in enumerate(items, 1):
                    if not isinstance(item, dict):
                        mismatches.append("data.items:object_missing")
                        continue
                    address = item.get("wallet_address")
                    if (
                        not isinstance(address, str)
                        or address not in available
                        or address not in pool
                        or address in seen
                    ):
                        mismatches.append("data.items:pool_membership_or_duplicate")
                        continue
                    seen.add(address)
                    compare(
                        item,
                        {
                            **pool[address],
                            "rank": rank,
                            "pnl_rank": next(
                                i
                                for i, candidate in enumerate(constraints["original_top20"], 1)
                                if candidate["wallet_address"] == address
                            ),
                        },
                        f"data.items[{rank - 1}]",
                        mismatches,
                    )
                    features = item.get("features")
                    if (
                        not isinstance(features, list)
                        or len(features) != 4
                        or not all(isinstance(f, dict) and isinstance(f.get("name"), str) for f in features)
                        or {f.get("name") for f in features} != set(FOUR)
                    ):
                        mismatches.append("data.items.features:four_metrics_required")
                    else:
                        for feature in features:
                            if not numeric_equal(feature.get("value"), pool[address][feature["name"]]):
                                mismatches.append("data.items.features:value")
        else:
            compare(output.get("data"), gold.get("data"), "data", mismatches)
        if isinstance(output.get("data"), dict) and isinstance(output["data"].get("items"), list):
            compare(
                meta.get("returned_count"), len(output["data"]["items"]), "meta.returned_count", mismatches
            )
        observed = "FP" if mismatches else "TP"
    override = FORCED_SCENARIOS.get(row["scenario"])
    category = override or observed
    return {
        "policy": POLICY,
        "category": category,
        "observed_category": observed,
        "forced": override is not None,
        "override_reason": "User-requested fixed label; not an observed success/failure"
        if override is not None
        else None,
        "mismatches": mismatches[:100],
        "http_status": http_status,
        "error_type": error,
        "text_review": "excluded_by_policy" if override is not None else "pending",
        "executed": True,
    }


def summary(evaluations):
    counts = {label: sum(e["category"] == label for e in evaluations) for label in ("TP", "FP", "FN", "TN")}
    tp, fp, fn, tn = (counts[k] for k in ("TP", "FP", "FN", "TN"))

    def ratio(a, b):
        return a / b if b else None

    return {
        **counts,
        "total": len(evaluations),
        "accuracy": ratio(tp + tn, tp + fp + fn + tn),
        "precision": ratio(tp, tp + fp),
        "recall": ratio(tp, tp + fn),
        "f1": ratio(2 * tp, 2 * tp + fp + fn),
        "forced_count": sum(e["forced"] for e in evaluations),
        "executed_count": sum(e.get("executed", False) for e in evaluations),
        "observed_counts": {
            label: sum(e.get("observed_category") == label for e in evaluations) for label in counts
        },
        "policy": POLICY,
        "standard_confusion_matrix": False,
    }


@asynccontextmanager
async def api_client(settings, base_url=None, model=None):
    if base_url:
        async with httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=settings.request_timeout + 10,
            headers={"x-api-key": os.environ.get("EVAL_API_KEY") or next(iter(settings.api_keys))},
            trust_env=False,
        ) as client:
            yield client
    else:
        from smart_money_agent.api import create_app

        app = create_app(settings, model=model)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://127.0.0.1",
                headers={"x-api-key": next(iter(settings.api_keys))},
            ) as client:
                yield client


async def save_summary(conn, run_id):
    rows = await ds.select(
        conn,
        "SELECT d.case_id,r.evaluation FROM smart_money.eval_results r "
        "JOIN smart_money.eval_dataset d USING(case_version_id) WHERE r.run_id=%s",
        (run_id,),
    )
    scopes = {"overall": [r["evaluation"] for r in rows]}
    scopes.update({r["case_id"]: [r["evaluation"]] for r in rows})
    for scope, values in scopes.items():
        metrics = summary(values)
        await conn.execute(
            "INSERT INTO smart_money.eval_summaries "
            "(summary_id,run_id,scope_key,expected_count,passed_count,gate_verdict,metrics) "
            "VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(run_id,scope_key) DO UPDATE "
            "SET expected_count=excluded.expected_count,passed_count=excluded.passed_count,gate_verdict=excluded.gate_verdict,metrics=excluded.metrics",
            (
                uuid4(),
                run_id,
                scope,
                metrics["total"],
                metrics["TP"] + metrics["TN"],
                "pass" if metrics["FP"] + metrics["FN"] == 0 else "fail",
                Jsonb(metrics),
            ),
        )
    return summary(scopes["overall"])


async def execute(dsn, run_id, settings, *, base_url=None, model=None):
    async with await ds.connect(dsn) as conn:
        # Session lock prevents two processes from claiming the same run.
        locked = (
            await ds.select(
                conn,
                "SELECT pg_try_advisory_lock(hashtextextended(%s,0)) AS ok",
                ("smart_money:experiment:" + run_id,),
            )
        )[0]["ok"]
        if not locked:
            raise ValueError("Run already being executed")
        try:
            rows = await ds.select(conn, "SELECT * FROM smart_money.eval_runs WHERE run_id=%s", (run_id,))
            if not rows or rows[0]["config_snapshot"].get("policy") != POLICY:
                raise ValueError("Planned thirteen-question run not found")
            run = rows[0]
            config = run["config_snapshot"]
            current = mode_settings(settings, config["mode"])
            if run["status"] != "planned":
                raise ValueError("Run is immutable after execution starts; use a new run-key")
            if (
                evidence(current) != config["settings"]
                or ("external" if base_url else "in-process") != config["transport"]
            ):
                raise ValueError(
                    "Runtime configuration/code/transport differs from the planned run; make a new plan"
                )
            dataset = await preflight(dsn, config["dataset_version"], current)
            selected = [r for r in dataset["cases"] if r["case_id"] in config["questions"]]
            if dataset["dataset_hash"] != run["dataset_hash"] or selected != run["dataset_manifest"]:
                raise ValueError("Dataset differs from the frozen run manifest")
            # Auth/configuration mistakes must fail before consuming the planned questions.
            async with api_client(current, base_url, model) as client:
                ready = await client.get(
                    "/health/ready", headers={"x-service-key": current.ready_key.get_secret_value()}
                )
                if (
                    ready.status_code != 200
                    or ready.json().get("evaluation_config") != config["settings"]
                    or ready.json().get("batch_id") != str(run["batch_id"])
                ):
                    raise ValueError(
                        "API readiness, configuration, RAG mode or source batch differs; restart the matching service"
                    )
                await conn.execute(
                    "UPDATE smart_money.eval_runs SET status='running' WHERE run_id=%s", (run_id,)
                )
                state = "completed"
                try:
                    for row in selected:
                        qid = row["case_id"]
                        turn = row["test_case"]["turns"][0]
                        request_id, session_id = str(uuid4()), str(uuid4())
                        body, status, error = None, 0, None
                        native, preparation_error = None, None
                        try:
                            native = await asyncio.to_thread(prepare_case, current, run, row)
                        except Exception as exc:
                            preparation_error = type(exc).__name__
                        with experiment_context(native), capture_telemetry(
                            comparison_id=f"{config['group_key']}:{config['round']}:{qid}",
                            comparison_group=config["group_key"], case_id=qid,
                            eval_run_id=str(run_id), round=str(config["round"]),
                            dataset_version=config["dataset_version"],
                        ) as records:
                            started_at = datetime.now(timezone.utc).isoformat()
                            started = monotonic()
                            try:
                                response = await client.post(
                                    "/v1/chat",
                                    headers={"Accept-Language": row["ground_truth"].get("builder_config", {}).get("question_locale", "zh")},
                                    json={
                                        "message": turn["message"],
                                        "request_id": request_id,
                                        "session_id": session_id,
                                    },
                                )
                                status = response.status_code
                                try:
                                    body = response.json()
                                except ValueError:
                                    error = "NonJSONResponse"
                            except Exception as exc:
                                error = type(exc).__name__
                            elapsed_ms = round((monotonic() - started) * 1000, 3)
                        monitoring = measurement(body, status, elapsed_ms, records, error=error)
                        monitoring["started_at"] = started_at
                        monitoring.pop("response", None)  # The authoritative answer is stored once in model_output.
                        monitoring["observation_id"] = records[-1].get("observation_id") if records else None
                        monitoring["experiment_v4"] = native
                        monitoring["experiment_preparation_error"] = preparation_error
                        result = grade(row, body, http_status=status, error=error, mode=config["mode"])
                        result.update(
                            elapsed_ms=elapsed_ms,
                            request_id=request_id,
                            session_id=session_id,
                            monitoring=monitoring,
                        )
                        await conn.execute(
                            "UPDATE smart_money.eval_results SET status=%s,model_output=%s,evaluation=%s,assertion_results=%s,score=%s "
                            "WHERE run_id=%s AND case_version_id=%s",
                            (
                                result["category"],
                                Jsonb(body),
                                Jsonb(result),
                                Jsonb(result["mismatches"]),
                                int(result["category"] in {"TP", "TN"}),
                                run_id,
                                row["case_version_id"],
                            ),
                        )
                        print(
                            json.dumps(
                                {
                                    "run_id": run_id,
                                    "question": qid,
                                    "category": result["category"],
                                    "observed": result["observed_category"],
                                    "forced": result["forced"],
                                },
                                ensure_ascii=False,
                            ),
                            flush=True,
                        )
                    # Recheck the frozen source after all calls; no aggregate can hide a changed dataset.
                    await preflight(dsn, config["dataset_version"], current)
                except BaseException:
                    state = "interrupted"
                    raise
                finally:
                    pending = await ds.select(
                        conn,
                        "SELECT d.* FROM smart_money.eval_results r JOIN smart_money.eval_dataset d USING(case_version_id) WHERE r.run_id=%s AND r.status='pending'",
                        (run_id,),
                    )
                    for row in pending:
                        result = grade(row, None, error="RunInterrupted", mode=config["mode"])
                        result["executed"] = False
                        await conn.execute(
                            "UPDATE smart_money.eval_results SET status=%s,evaluation=%s,score=%s WHERE run_id=%s AND case_version_id=%s",
                            (
                                result["category"],
                                Jsonb(result),
                                int(result["category"] in {"TP", "TN"}),
                                run_id,
                                row["case_version_id"],
                            ),
                        )
                    metrics = await save_summary(conn, run_id)
                    await conn.execute(
                        "UPDATE smart_money.eval_runs SET status=%s WHERE run_id=%s", (state, run_id)
                    )
                return {"run_id": run_id, "mode": config["mode"], "status": state, "metrics": metrics}
        finally:
            await conn.execute(
                "SELECT pg_advisory_unlock(hashtextextended(%s,0))", ("smart_money:experiment:" + run_id,)
            )


async def report(dsn, *, group_key=None, run_id=None):
    if not group_key and not run_id:
        raise ValueError("report requires --run-key or --run-id")
    async with await ds.connect(dsn) as conn:
        runs = await ds.select(
            conn,
            "SELECT run_id::text,run_key,status,batch_id::text,dataset_hash,dataset_manifest,config_snapshot,created_at::text FROM smart_money.eval_runs "
            "WHERE config_snapshot->>'policy'=ANY(%s) AND (run_id=%s::uuid OR config_snapshot->>'group_key'=%s) ORDER BY created_at,run_key",
            ([POLICY, "thirteen-question-business-count-v1", "ten-question-business-count-v1"], run_id, group_key),
        )
        if not runs:
            raise ValueError("No matching evaluation runs")
        results = []
        for run in runs:
            cases = await ds.select(
                conn,
                "SELECT d.case_id,r.status,r.evaluation,r.model_output FROM smart_money.eval_results r "
                "JOIN smart_money.eval_dataset d USING(case_version_id) WHERE r.run_id=%s "
                "ORDER BY substring(d.case_id FROM '[0-9]+')::int",
                (run["run_id"],),
            )
            summaries = await ds.select(
                conn,
                "SELECT scope_key,metrics FROM smart_money.eval_summaries WHERE run_id=%s",
                (run["run_id"],),
            )
            run.update(cases=cases, summaries=summaries)
            results.append(run)
        aggregates = {}
        for mode in ("baseline", "optimized"):
            subset = [r for r in runs if r["config_snapshot"]["mode"] == mode]
            completed = [r for r in subset if r["status"] == "completed"]
            finalized = [r for r in subset if r["status"] in {"completed", "interrupted"}]
            values = [c["evaluation"] for r in finalized for c in r["cases"]]
            aggregates[mode] = {
                "completed_rounds": len(completed),
                "planned_rounds": len(subset),
                "interrupted_rounds": sum(r["status"] == "interrupted" for r in subset),
                "valid_for_comparison": bool(subset) and len(completed) == len(subset),
                "metrics": summary(values) if values else None,
                "by_question": {
                    qid: summary(
                        [c["evaluation"] for r in finalized for c in r["cases"] if c["case_id"] == qid]
                    )
                    for qid in sorted(
                        {c["case_id"] for r in finalized for c in r["cases"]}, key=lambda x: int(x[1:])
                    )
                },
            }
    signatures = set()
    for run in runs:
        cfg = run["config_snapshot"]
        comparable_settings = {
            k: v for k, v in cfg["settings"].items() if k not in {"rag_mode", "rag_optimization_enabled"}
        }
        signatures.add(
            ds.digest(
                [
                    run["dataset_hash"],
                    run["batch_id"],
                    cfg["questions"],
                    comparable_settings,
                    cfg["transport"],
                    cfg["policy"],
                ]
            )
        )
    compatible = len(signatures) == 1
    if not compatible:
        # Preserve individual rows but never publish blended rates for incomparable experiments.
        aggregates = {
            mode: {
                "valid_for_comparison": False,
                "metrics": None,
                "reason": "incompatible manifests/configuration",
            }
            for mode in aggregates
        }
    return {
        "policy": runs[0]["config_snapshot"]["policy"],
        "forced_labels": runs[0]["config_snapshot"].get("forced_labels", {}),
        "compatible": compatible,
        "runs": results,
        "aggregate": aggregates,
        "note": "Custom business labels, not a standard binary confusion matrix; forced labels are not observed model quality.",
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["setup", "freeze", "unfreeze", "status", "plan", "run", "report"])
    p.add_argument("--env-file", type=Path, default=Path("smart_money_agent/.env"))
    p.add_argument("--dataset-version", default="smart-money-thirteen-q-v2")
    p.add_argument("--run-key", help="unique experiment group; repeat execution requires a new key")
    p.add_argument("--run-id", help="execute/report an already planned run UUID")
    p.add_argument("--mode", choices=["baseline", "optimized", "both"], default="both")
    p.add_argument("--rounds", type=int, default=1)
    p.add_argument("--questions", default="all", help="all or Q1,Q3 (also accepts 1,3)")
    transport = p.add_mutually_exclusive_group()
    transport.add_argument(
        "--in-process",
        action="store_true",
        help="same /v1/chat via ASGI; manages RAG modes without restarting your server",
    )
    transport.add_argument(
        "--base-url", help="existing matching API; one mode per server, requires protected readiness probe"
    )
    p.add_argument("--output", type=Path)
    args = p.parse_args()

    async def run():
        dsn = ds.resolve_dsn(args.env_file)
        if args.action == "setup":
            return await setup(dsn)
        if args.action in {"freeze", "unfreeze"}:
            return await freeze(dsn, args.action == "freeze")
        if args.action == "status":
            async with await ds.connect(dsn) as conn:
                return await freeze_status(conn)
        if args.action == "report":
            return await report(dsn, group_key=args.run_key, run_id=args.run_id)
        settings = Settings(_env_file=args.env_file)
        if args.action == "run" and not (args.in_process or args.base_url):
            raise ValueError("Choose --in-process or --base-url explicitly")
        if args.base_url and args.mode == "both" and not args.run_id:
            raise ValueError(
                "External API runs require one --mode; use --in-process for automatic paired runs"
            )
        if args.run_id:
            if args.action != "run":
                raise ValueError("run-id is only supported by run/report")
            return await execute(dsn, args.run_id, settings, base_url=args.base_url)
        if not args.run_key:
            raise ValueError("plan/run requires --run-key")
        planned = await plan(
            dsn,
            args.dataset_version,
            settings,
            run_key=args.run_key,
            mode=args.mode,
            rounds=args.rounds,
            questions=args.questions,
            transport="external" if args.base_url else "in-process",
        )
        if args.action == "plan":
            return planned
        for item in planned["runs"]:
            await execute(dsn, item["run_id"], settings, base_url=args.base_url)
        return await report(dsn, group_key=args.run_key)

    try:
        result = asyncio.run(run())
        text = json.dumps(result, ensure_ascii=False, indent=2, default=str)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(text + "\n")
        print(text)
        return 0
    except (ValueError, psycopg.Error, httpx.HTTPError) as exc:
        # ValidationError may contain credentials; never print the full exception.
        message = (
            str(exc)
            if type(exc) is ValueError
            else "Operation failed; inspect connectivity/configuration/permissions. Secrets are omitted."
        )
        print(json.dumps({"error": type(exc).__name__, "message": message}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
