"""Deterministic repeat statistics and real SDK dashboard HTTP contract, without cloud/model costs."""

from copy import deepcopy
from datetime import datetime, timezone
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
from langfuse import Langfuse
import pytest

from smart_money_agent import eval_suite_cli as suite
from smart_money_agent import repeat_dashboard as dashboard
from smart_money_agent.repeat_statistics import distribution, repeat_report, score_prefix


def response(wallet="wallet-A", pnl="10"):
    return {
        "status": "ok",
        "scenario": "similar_short",
        "data": {
            "kind": "similar_wallets",
            "items": [
                {
                    "wallet_address": wallet,
                    "rank": 1,
                    "pnl_sol": pnl,
                    "roi": "0.2",
                    "win_rate": "0.7",
                    "trade_count": 10,
                }
            ],
        },
        "meta": {"window_days": 30, "requested_count": 1},
    }


def report(rounds=3, modes=("baseline", "optimized")):
    result = {"compatible": True, "runs": [], "aggregate": {}}
    source = {
        "case_id": "Q4",
        "scenario": "similar_short",
        "case_version_id": "source-v1",
        "test_case": {"turns": [{"message": "original question"}]},
        "ground_truth": {"expected_response": response()},
    }
    for number in range(1, rounds + 1):
        for mode in modes:
            duration = (100 if mode == "baseline" else 70) + number
            result["runs"].append(
                {
                    "run_id": f"{mode}-{number}",
                    "run_key": f"repeat-test:{mode}:{number}",
                    "status": "completed",
                    "created_at": "2026-11-26T00:00:00+00:00",
                    "dataset_hash": "frozen-hash",
                    "batch_id": "frozen-batch",
                    "dataset_manifest": [deepcopy(source)],
                    "config_snapshot": {
                        "group_key": "repeat-test",
                        "mode": mode,
                        "round": number,
                        "questions": ["Q4"],
                        "dataset_version": "frozen-v1",
                        "settings": {"model_mode": "mock", "rag_mode": mode},
                    },
                    "summaries": [],
                    "cases": [
                        {
                            "case_id": "Q4",
                            "model_output": response(),
                            "evaluation": {
                                "executed": True,
                                "http_status": 200,
                                "category": "TP",
                                "observed_category": "TP",
                                "monitoring": {
                                    "trace_id": f"{mode}-{number}-trace",
                                    "observation_id": "root",
                                    "started_at": f"2026-11-26T00:00:{number:02d}+00:00",
                                    "request_ms": duration,
                                    "retrieval_ms": duration / 2,
                                    "sql_ms": duration / 3,
                                    "usage_complete": True,
                                    "tokens": {"input": 100, "output": 20, "total": 120},
                                },
                            },
                        }
                    ],
                }
            )
    return result


def case(data, mode, number):
    return next(
        run["cases"][0]
        for run in data["runs"]
        if run["config_snapshot"]["mode"] == mode and run["config_snapshot"]["round"] == number
    )


def test_exact_statistics_and_valid_pair_denominators():
    stats = repeat_report(report())
    q = stats["questions"]["Q4"]
    base = q["by_mode"]["baseline"]
    assert base["correct_rate"] == base["consistency_rate"] == base["usage_coverage"] == 1
    assert base["planned"] == base["executed"] == 3 and base["failed"] == 0
    assert base["request_ms"]["median"] == 102 and base["request_ms"]["p95"] == 103
    assert base["tokens"]["total"]["mean"] == 120
    assert q["paired"]["request_ms"]["improved_rate"] == 1
    assert q["paired"]["request_ms"]["mean_saved"] == 30
    assert q["paired"]["total_tokens"]["improved_rate"] == 0  # Ties are not wins.
    assert q["paired"]["correctness_regressions"] == 0
    assert distribution([])["p95"] is None
    assert distribution([float("nan"), None, -1])["count"] == 0


def test_drift_uses_numeric_business_projection_and_excludes_prose():
    data = report()
    case(data, "baseline", 1)["model_output"]["data"]["items"][0]["pnl_sol"] = "10.00"
    case(data, "baseline", 2)["model_output"].update(
        message="different text", analysis={"summary": "new text"}
    )
    case(data, "baseline", 3)["model_output"] = response("wallet-B")
    q = repeat_report(data)["questions"]["Q4"]
    assert q["by_mode"]["baseline"]["consistency_rate"] == pytest.approx(2 / 3)
    assert q["by_mode"]["optimized"]["consistency_rate"] == 1
    assert q["by_mode"]["baseline"]["correct_rate"] == 1  # Independent standard-answer evaluator.


def test_fast_failures_pending_wrong_answers_and_unknown_usage_are_not_improvements():
    data = report()
    failed = case(data, "optimized", 1)
    failed["model_output"] = {"status": "error", "code": "MODEL_TIMEOUT"}
    failed["evaluation"].update(http_status=503, category="TP", observed_category="FN", forced=True)
    failed["evaluation"]["monitoring"].update(request_ms=1)
    wrong = case(data, "optimized", 2)
    wrong["evaluation"].update(observed_category="FP")
    wrong["evaluation"]["monitoring"].update(usage_complete=False, tokens={"input": 1, "total": 1})
    pending = case(data, "optimized", 3)
    pending.update(evaluation={"executed": False}, model_output=None)
    q = repeat_report(data)["questions"]["Q4"]
    optimized = q["by_mode"]["optimized"]
    assert optimized["planned"] == 3 and optimized["executed"] == 2 and optimized["pending"] == 1
    assert optimized["correct_rate"] == 0 and optimized["correctness_unknown"] == 1
    assert optimized["failure_rate"] == 0.5
    assert optimized["request_ms"]["count"] == 1
    assert optimized["tokens"]["total"]["mean"] is None
    assert q["paired"]["request_ms"]["eligible"] == 0
    assert q["paired"]["request_ms"]["improved_rate"] is None
    assert q["paired"]["correctness_regressions"] == 2


def test_single_mode_single_round_and_incompatible_inputs():
    data = report(1, ("baseline",))
    q = repeat_report(data)["questions"]["Q4"]
    assert q["by_mode"]["baseline"]["consistency_rate"] is None
    assert q["paired"]["request_ms"]["eligible"] == 0
    data = report()
    data["runs"][-1]["dataset_manifest"][0]["test_case"]["turns"][0]["message"] = "changed question"
    stats = repeat_report(data)
    assert not stats["questions"]["Q4"]["compatible"] and not stats["samples"]
    with pytest.raises(ValueError, match="CompatibleSingleRepeatGroupRequired"):
        dashboard.dashboard_spec(data)


def test_unknown_grades_and_absent_telemetry_are_not_fake_passes_or_zeroes():
    data = report()
    for run in data["runs"]:
        run["cases"][0]["evaluation"].pop("observed_category")
        run["cases"][0]["evaluation"]["monitoring"] = {}
    q = repeat_report(data)["questions"]["Q4"]
    assert q["by_mode"]["baseline"]["correct_rate"] is None
    assert q["by_mode"]["baseline"]["request_ms"]["median"] is None
    assert q["by_mode"]["baseline"]["tokens"]["total"]["mean"] is None
    assert q["paired"]["request_ms"]["eligible"] == 0


def test_score_samples_summary_anchors_and_batch_namespace_are_idempotent():
    stats = repeat_report(report())
    events = list(dashboard.score_events(stats))
    prefix = score_prefix("repeat-test", "Q4", "baseline")
    correct = [(s, n, v) for s, n, v in events if n == prefix + ".correct"]
    assert len(correct) == 3 and all(v == 1 for _, _, v in correct)
    anchors = [(s, v) for s, n, v in events if n == prefix + ".summary.planned"]
    assert len(anchors) == 1 and anchors[0][0]["round"] == 3 and anchors[0][1] == 3
    assert score_prefix("other-test", "Q4", "baseline") != prefix
    client = SimpleNamespace(create_score=lambda **kw: saved.append(kw))
    saved = []
    linked = {(s["round"], s["case_id"], s["mode"]) for s in stats["samples"]}
    dashboard.publish_scores(client, report(), linked)
    first = [(s["score_id"], s["timestamp"]) for s in saved]
    saved.clear()
    dashboard.publish_scores(client, report(), linked)
    assert [(s["score_id"], s["timestamp"]) for s in saved] == first
    assert len(first) == len(set(first))
    assert saved[0]["timestamp"] == datetime(2026, 11, 26, 0, 0, 1, tzinfo=timezone.utc)
    saved.clear()
    dashboard.publish_scores(client, report(), {(1, "Q4", "baseline")})
    assert not any(".summary." in s["name"] for s in saved)


class DashboardServer:
    """Exercise the installed generated SDK serialization and readback, including camelCase."""

    def __init__(self):
        self.dashboards, self.widgets, self.requests = {}, {}, []
        self.fail_readback = False

    def __call__(self, request):
        path = request.url.path.split("/unstable/")[1].split("/")
        collection = self.widgets if path[0] == "dashboard-widgets" else self.dashboards
        self.requests.append((request.method, request.url.path))
        payload = json.loads(request.content) if request.content else {}
        if len(path) == 1 and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "data": list(collection.values()),
                    "meta": {"page": 1, "limit": 100, "totalItems": len(collection), "totalPages": 1},
                },
            )
        if len(path) == 1 and request.method == "POST":
            key = f"id-{len(collection) + 1}"
            value = {
                "id": key,
                "createdAt": "2026-11-26T00:00:00Z",
                "updatedAt": "2026-11-26T00:00:00Z",
                **payload,
            }
            if collection is self.widgets:
                value.setdefault("chartConfig", {"type": payload["chartType"]})
            else:
                value.setdefault("definition", {"widgets": []})
                value.setdefault("filters", [])
            collection[key] = value
            return httpx.Response(200, json=value)
        value = collection[path[1]]
        if request.method == "PATCH":
            value.update(payload)
        if self.fail_readback and collection is self.dashboards and request.method == "GET":
            value = {**value, "definition": {"widgets": []}}
        return httpx.Response(200, json=value)


def sdk_client(server):
    stub = Langfuse(public_key="pk-test", secret_key="sk-test", tracing_enabled=False)
    api = type(stub.api)(
        base_url="https://langfuse.test",
        username="pk-test",
        password="sk-test",
        httpx_client=httpx.Client(transport=httpx.MockTransport(server)),
    )
    return SimpleNamespace(api=api)


def test_real_sdk_provisions_two_modes_readback_and_reuses_without_duplicate_widgets():
    server = DashboardServer()
    client = sdk_client(server)
    first = dashboard.provision(None, report(), client=client)
    assert first["status"] == "created_or_reused" and first["widget_count"] == 10
    assert len(server.widgets) == 10 and len(server.dashboards) == 1
    modes = json.dumps(list(server.widgets.values()))
    assert "baseline" in modes and "optimized" in modes
    assert "paired_total_tokens_improved_rate" in modes
    assert all(w["view"] == "scores-numeric" for w in server.widgets.values())
    second = dashboard.provision(None, report(), client=client)
    assert second["dashboard_id"] == first["dashboard_id"]
    assert sum(method == "POST" for method, path in server.requests) == 11
    assert all(method != "DELETE" for method, path in server.requests)
    server.fail_readback = True
    with pytest.raises(ValueError, match="DashboardReadbackMismatch"):
        dashboard.provision(None, report(), client=client)


async def test_alternating_execution_artifacts_reexport_and_failed_dashboard_are_visible(
    tmp_path, monkeypatch
):
    data = report(2)
    calls = []
    monkeypatch.setattr(suite, "prepare", AsyncMock(return_value={"batch_id": "batch"}))
    planned = [
        {
            "run_id": r["run_id"],
            "run_key": r["run_key"],
            "mode": r["config_snapshot"]["mode"],
            "round": r["config_snapshot"]["round"],
        }
        for r in data["runs"]
    ]
    monkeypatch.setattr(suite.experiments, "plan", AsyncMock(return_value={"runs": planned}))

    async def execute(dsn, run_id, settings, **kw):
        calls.append(run_id)

    monkeypatch.setattr(suite.experiments, "execute", execute)
    monkeypatch.setattr(suite.experiments, "report", AsyncMock(return_value=data))
    monkeypatch.setattr(suite, "publish_report", lambda *a: {"status": "verified"})
    monkeypatch.setattr(dashboard, "provision", lambda *a: (_ for _ in ()).throw(ConnectionError("secret")))
    settings = SimpleNamespace(langfuse_experiments_enabled=True, model_mode="mock")
    result = await suite.run_suite(
        "unused",
        "frozen",
        settings,
        output_dir=tmp_path,
        run_key="repeat-test",
        rounds=2,
        questions="Q4",
        execution_order="alternating",
        dashboard=True,
    )
    assert calls == ["baseline-1", "optimized-1", "baseline-2", "optimized-2"]
    assert result["langfuse_dashboard"] == {"status": "failed", "error_type": "ConnectionError"}
    saved = json.loads((tmp_path / "repeat-test" / "report.json").read_text())
    assert saved["suite"]["display_order"] == "alternating"
    assert saved["repeat_statistics"]["questions"]["Q4"]["by_mode"]["baseline"]["planned"] == 2
    assert (tmp_path / "repeat-test" / "repeat_samples.csv").exists()
    assert "secret" not in (tmp_path / "repeat-test" / "langfuse_dashboard.json").read_text()
    again = await suite.export_suite("unused", "repeat-test", tmp_path)
    assert again["langfuse_dashboard"] == result["langfuse_dashboard"]
    assert len(calls) == 4  # Re-export never reruns models.


async def test_repeated_questions_real_api_frozen_database_and_unknown_mock_usage(
    database, settings, wallets, tmp_path
):
    from uuid import uuid4
    from smart_money_agent import dataset_cli as ds, experiment_cli as ex

    version = "repeat-" + uuid4().hex
    await ex.setup(database["admin"])
    await ds.build(database["role"]("eval"), version, short=wallets[0], long=wallets[1])
    try:
        result = await suite.run_suite(
            database["role"]("eval"),
            version,
            settings,
            output_dir=tmp_path,
            run_key="repeat-real-api",
            rounds=2,
            questions="Q9,Q10",
            execution_order="alternating",
        )
        assert result["complete"] and result["compatible"]
        saved = json.loads((tmp_path / "repeat-real-api" / "report.json").read_text())
        assert len(saved["repeat_statistics"]["samples"]) == 8
        for question in saved["repeat_statistics"]["questions"].values():
            assert question["paired"]["planned"] == question["paired"]["both_executed"] == 2
            assert question["paired"]["total_tokens"]["eligible"] == 0
            for summary in question["by_mode"].values():
                assert summary["executed"] == 2 and summary["correct_rate"] == 1
                assert summary["consistency_rate"] == 1 and summary["usage_coverage"] == 0
                assert summary["tokens"]["total"]["mean"] is None
                assert summary["request_ms"]["count"] == 2
        cases = [case for run in saved["runs"] for case in run["cases"]]
        assert len({c["evaluation"]["request_id"] for c in cases}) == 8
        assert len({c["evaluation"]["session_id"] for c in cases}) == 8
        assert all(c["evaluation"]["monitoring"]["started_at"] for c in cases)
        async with await ds.connect(database["role"]("eval")) as conn:
            assert (await ex.freeze_status(conn))["enabled"]
    finally:
        await ex.freeze(database["role"]("eval"), False)


def test_repeat_command_passes_original_question_repeats_and_alternating_mode(tmp_path, monkeypatch):
    import sys
    from smart_money_agent import repeat_cli

    result = {
        "complete": True,
        "compatible": True,
        "langfuse_export": {"status": "verified"},
        "langfuse_dashboard": {"status": "created_or_reused"},
    }
    execute = AsyncMock(return_value=result)
    monkeypatch.setattr(suite, "run_suite", execute)
    monkeypatch.setattr(suite, "display", lambda result: None)
    monkeypatch.setattr(repeat_cli, "Settings", lambda **kwargs: "settings")
    monkeypatch.setattr(repeat_cli.ds, "resolve_dsn", lambda *args: "isolated")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "repeat_cli",
            "--dataset-version",
            "frozen-v1",
            "--questions",
            "Q8",
            "--repeats",
            "4",
            "--output-dir",
            str(tmp_path),
        ],
    )
    assert repeat_cli.main() == 0
    assert execute.call_args.args == ("isolated", "frozen-v1", "settings")
    assert execute.call_args.kwargs["rounds"] == 4
    assert execute.call_args.kwargs["questions"] == "Q8"
    assert execute.call_args.kwargs["execution_order"] == "alternating"
    assert execute.call_args.kwargs["mode"] == "both" and execute.call_args.kwargs["dashboard"]


def test_dashboard_retry_refreshes_publication_state_without_changing_original_results(tmp_path, monkeypatch):
    import sys
    from smart_money_agent import langfuse_comparison, settings

    saved = report()
    saved["langfuse_dashboard"] = {"status": "failed"}
    path = tmp_path / "report.json"
    path.write_text(json.dumps(saved))
    monkeypatch.setattr(settings, "Settings", lambda **kwargs: None)
    monkeypatch.setattr(langfuse_comparison, "publish_report", lambda *a: {"status": "verified"})
    monkeypatch.setattr(
        dashboard, "provision", lambda *a: {"status": "created_or_reused", "dashboard_id": "test"}
    )
    monkeypatch.setattr(sys, "argv", ["repeat_dashboard", "--report-file", str(path)])
    assert dashboard.main() == 0
    updated = json.loads(path.read_text())
    assert updated["runs"] == saved["runs"]
    assert updated["langfuse_dashboard"]["status"] == "created_or_reused"
    assert updated["repeat_statistics"]["questions"]["Q4"]["by_mode"]["baseline"]["planned"] == 3
