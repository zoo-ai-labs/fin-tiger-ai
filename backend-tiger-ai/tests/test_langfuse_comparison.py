"""Real SDK export in memory + real temporary PostgreSQL, never business/cloud writes."""
# ruff: noqa: F811

import asyncio
from copy import deepcopy
import json
from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from smart_money_agent import dataset_cli as ds, experiment_cli as ex, eval_suite_cli as suite
from smart_money_agent.langfuse_comparison import publish_report, publish_interactive
from smart_money_agent.llm.providers import LiveModel
from smart_money_agent.models import ChatRequest
from smart_money_agent.observability import Audit, capture_telemetry, observe, telemetry_content
from smart_money_agent.rag_comparison import measurement, pair, paired_report
from smart_money_agent.responses import envelope
from smart_money_agent.settings import Settings
from test_observability import telemetry  # noqa: F401


def body(wallet="wallet-A", pnl="12.00", **meta):
    return {
        "status": "ok",
        "code": "OK",
        "scenario": "similar_short",
        "message": "summary",
        "analysis": {"summary": "different prose is allowed"},
        "meta": {"window_days": 30, "requested_count": 2, "batch_id": "batch", **meta},
        "data": {
            "kind": "similar_wallets",
            "items": [
                {
                    "wallet_address": wallet,
                    "rank": 1,
                    "pnl_sol": pnl,
                    "roi": "0.2",
                    "win_rate": "0.7",
                    "trade_count": 4,
                    "evidence_id": str(uuid4()),
                    "matched_metrics": ["roi", "pnl_sol"],
                }
            ],
        },
    }


def measured(value, **kwargs):
    return measurement(
        value,
        200,
        10,
        [{"duration_ms": 9, "steps": [], "tokens": {"input": None, "output": None, "total": None}}],
        **kwargs,
    )


def test_consistency_is_numeric_and_ignores_prose_and_evidence():
    a, b = body(), body(pnl="12")
    b["message"] = "new sentence"
    b["data"]["items"][0]["matched_metrics"].reverse()
    result = pair(measured(a), measured(b))
    assert result["structured_equal"] is True and result["wallet_set_equal"] is True
    assert result["metrics_equal_on_common_wallets"] is True
    b["data"]["items"][0]["pnl_sol"] = "12.000000001"
    result = pair(measured(a), measured(b))
    assert result["structured_equal"] is False and "pnl_sol" in str(result["differences"])
    assert result["wallet_set_equal"] is True


def test_wrong_membership_missing_fields_failed_calls_and_incompatible_runs():
    a, b = body(), body("wallet-B")
    assert pair(measured(a), measured(b))["wallet_set_equal"] is False
    assert pair(measured(a), measured(b))["metrics_equal_on_common_wallets"] is None
    del b["data"]["items"][0]["roi"]
    assert any("roi" in p for p in pair(measured(a), measured(b))["differences"])
    failed = measurement({"status": "error", "code": "DATA_STALE"}, 503, 5)
    assert pair(failed, failed)["structured_equal"] is None
    assert pair(measured(a), measured(a), compatible=False)["comparison_available"] is False


def test_max_diversity_objective_is_compared_with_float_tolerance():
    a, b = body(), body()
    for value in (a, b):
        value["scenario"] = "max_diverse_wallets"
        value["meta"]["comparison_diagnostics"] = {"min_pair_distance": "0.2", "mean_pair_distance": "0.4"}
    b["meta"]["comparison_diagnostics"]["min_pair_distance"] = "0.2000000001"
    assert pair(measured(a), measured(b))["structured_equal"] is True
    b["meta"]["comparison_diagnostics"]["min_pair_distance"] = "0.3"
    assert pair(measured(a), measured(b))["structured_equal"] is False


def test_measurement_keeps_unknown_usage_nested_steps_and_actual_http_trace():
    record = {
        "duration_ms": 25,
        "trace_id": "current-trace",
        "tokens": {"input": 7, "output": None, "total": None},
        "usage_complete": False,
        "steps": [
            {"name": "retrieval.optimized", "type": "retriever", "duration_ms": 10},
            {"name": "database.execute", "type": "span", "duration_ms": 8},
            {
                "name": "llm.route",
                "type": "generation",
                "duration_ms": 5,
                "attempt": 1,
                "error": {"code": "MODEL_TIMEOUT"},
            },
        ],
    }
    result = measurement(body(trace_id="old-cached-trace"), 200, 28, [record])
    assert result["trace_id"] == "current-trace"
    assert result["request_ms"] == 25 and result["retrieval_ms"] == 10 and result["sql_ms"] == 8
    assert result["llm_ms"] == 5 and result["retry_attempts"] == 1 and result["errors"]
    assert result["tokens"]["output"] is None and not result["usage_complete"]


async def test_content_policy_records_question_wire_result_and_final_answer(telemetry, monkeypatch):
    audit, exporter = telemetry
    audit.settings = audit.settings.model_copy(update={"langfuse_capture_content": True})
    monkeypatch.setattr(audit.lf, "create_score", lambda **kw: None)
    cfg = Settings(
        _env_file=None,
        reader_dsn="unused",
        session_dsn="unused",
        router_protocol="openai",
        router_model_id="test-model",
        router_base_url="https://model.test",
        router_api_key="NEVER-EXPORT-KEY",
    )
    model = LiveModel(
        cfg,
        httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    200,
                    json={
                        "choices": [{"message": {"content": '{"answer":"model-output-marker"}'}}],
                        "usage": {"prompt_tokens": 11, "completion_tokens": 5},
                    },
                )
            )
        ),
    )
    request = ChatRequest(request_id=uuid4(), session_id=uuid4(), message="question-input-marker")
    output = body()
    try:
        with capture_telemetry(comparison_id="paired-Q8", case_id="Q8") as records:
            with audit.request() as root:
                with audit.bind_request(request, "tester"):
                    await model.json("route", {"question": request.message}, monotonic() + 5)
                audit.finish_request(root, {**output, "response_content": output}, 200, 0.1)
        audit.lf.flush()
        spans = exporter.get_finished_spans()
        root = next(s for s in spans if s.name == "smart_money.request")
        generation = next(s for s in spans if s.name == "llm.route")
        assert json.loads(root.attributes["langfuse.observation.input"])["message"] == request.message
        assert json.loads(root.attributes["langfuse.observation.output"]) == output
        assert "question-input-marker" in generation.attributes["langfuse.observation.input"]
        assert "model-output-marker" in generation.attributes["langfuse.observation.output"]
        assert "NEVER-EXPORT-KEY" not in str([dict(s.attributes) for s in spans])
        assert records[0]["tokens"] == {"input": 11, "output": 5, "total": 16}
        assert records[0]["usage_complete"] and records[0]["comparison_id"] == "paired-Q8"
        assert records[0]["observation_id"]
    finally:
        await model.close()


async def test_full_http_root_output_and_summary_only_logging(telemetry, monkeypatch, caplog):
    import smart_money_agent.api as api

    caplog.set_level("INFO", logger="smart_money.audit")

    audit, exporter = telemetry
    audit.settings = audit.settings.model_copy(update={"langfuse_capture_content": True})
    monkeypatch.setattr(audit.lf, "create_score", lambda **kw: None)
    monkeypatch.setattr(api, "Audit", lambda *args: audit)
    monkeypatch.setattr(api, "Database", lambda *args: None)
    monkeypatch.setattr(api.RateLimiter, "check", AsyncMock())
    app = api.create_app(audit.settings)

    async def handle(request, principal):
        return envelope(request, message="final-output-marker"), 200

    app.state.service = SimpleNamespace(handle=handle)
    with capture_telemetry() as records:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            response = await client.post(
                "/v1/chat",
                headers={"x-api-key": next(iter(audit.settings.api_keys))},
                json={
                    "message": "http-question-marker",
                    "request_id": str(uuid4()),
                    "session_id": str(uuid4()),
                },
            )
    audit.lf.flush()
    root = next(s for s in exporter.get_finished_spans() if s.name == "smart_money.request")
    assert json.loads(root.attributes["langfuse.observation.output"]) == response.json()
    assert records[0]["duration_ms"] > 0 and records[0]["input_fingerprint"]
    assert "http-question-marker" not in caplog.text and "final-output-marker" not in caplog.text


async def test_content_truncation_and_structured_credential_redaction(telemetry):
    audit, _ = telemetry
    audit.settings = audit.settings.model_copy(update={"langfuse_content_max_chars": 1000})
    with audit.request():
        assert telemetry_content({"api_key": "secret", "nested": {"Authorization": "Bearer secret"}}) == {
            "api_key": "[REDACTED]",
            "nested": {"Authorization": "[REDACTED]"},
        }
        value = telemetry_content({"message": "x" * 2000})
        assert value["content_truncated"] and len(value["preview"]) == 1000


async def test_collectors_are_request_local_without_langfuse():
    cfg = Settings(_env_file=None, reader_dsn="unused", session_dsn="unused")
    audit = Audit(None, cfg)

    async def request(qid):
        with capture_telemetry(case_id=qid) as records:
            with audit.request() as root:
                with observe("stage-" + qid):
                    await asyncio.sleep(0)
                audit.finish_request(root, {}, 200, 0.01)
        return records

    a, b = await asyncio.gather(request("Q4"), request("Q8"))
    assert a[0]["steps"][0]["name"] == "stage-Q4"
    assert b[0]["steps"][0]["name"] == "stage-Q8"
    assert a[0]["tokens"]["total"] is None and not a[0]["usage_complete"]


async def test_manual_queue_publishes_only_manual_requests_and_recovers_from_cloud_failure(
    telemetry, monkeypatch
):
    import smart_money_agent.langfuse_comparison as publishing

    audit, _ = telemetry
    audit.settings = audit.settings.model_copy(
        update={"langfuse_capture_content": True, "langfuse_experiments_enabled": True}
    )
    monkeypatch.setattr(audit.lf, "create_score", lambda **kw: None)
    jobs = []

    def publish(client, settings, job):
        jobs.append(job)
        if len(jobs) == 1:
            raise ConnectionError("private-cloud-error")

    monkeypatch.setattr(publishing, "publish_interactive", publish)
    audit.experiment_worker = asyncio.create_task(audit._consume_experiments())
    request = ChatRequest(request_id=uuid4(), session_id=uuid4(), message="manual-question")
    for number in range(3):
        with capture_telemetry(**({"eval_run_id": "evaluation-run"} if number == 2 else {})):
            with audit.request() as root:
                with audit.bind_request(request, "tester"):
                    pass
                audit.finish_request(root, {**body(), "response_content": body()}, 200, 0.01)
    await asyncio.wait_for(audit.experiment_queue.join(), 2)
    assert len(jobs) == 2 and not audit.experiment_worker.done()
    assert jobs[0]["input"]["message"] == "manual-question"
    assert jobs[0]["summary"]["input_fingerprint"] == jobs[1]["summary"]["input_fingerprint"]
    assert jobs[0]["summary"]["trace_id"] != jobs[1]["summary"]["trace_id"]


class Missing(Exception):
    status_code = 404


class FakeLangfuse:
    def __init__(self):
        self.items, self.links, self.scores, self.datasets = [], [], [], []
        self.api = SimpleNamespace(
            datasets=SimpleNamespace(get=self.get_dataset),
            dataset_run_items=SimpleNamespace(create=self.create_link),
        )

    def get_dataset(self, name):
        if name not in self.datasets:
            raise Missing()
        return SimpleNamespace(id="dataset-" + name)

    def create_dataset(self, **kw):
        self.datasets.append(kw["name"])
        return SimpleNamespace(id="dataset-" + kw["name"])

    def create_dataset_item(self, **kw):
        self.items.append(kw)

    def create_link(self, **kw):
        self.links.append(kw)

    def create_score(self, **kw):
        self.scores.append(kw)

    def flush(self):
        pass

    def trace(self, trace_id):
        return [{"startTime": "2026-11-24T01:00:00Z"}]

    def item(self, context, trace_id, root_id, since):
        self.links.append({"run_name": context["run_name"], "trace_id": trace_id, "observation_id": root_id})
        return {"traceId": trace_id, "experimentItemId": context["item_id"], "id": root_id}

    def close(self):
        pass


def example_report():
    runs = []
    for mode in ("baseline", "optimized"):
        output = body(rag_mode=mode, trace_id=mode + "-trace")
        metric = measured(output)
        metric["trace_id"] = mode + "-trace"
        metric["observation_id"] = mode + "-root"
        runs.append(
            {
                "run_id": mode,
                "run_key": "group:" + mode + ":1",
                "status": "completed",
                "created_at": "2026-11-24T01:00:00+00:00",
                "dataset_hash": "a" * 64,
                "batch_id": "batch",
                "config_snapshot": {
                    "mode": mode,
                    "round": 1,
                    "group_key": "group",
                    "dataset_version": "test-v1",
                    "settings": {"model_mode": "mock"},
                },
                "dataset_manifest": [
                    {
                        "case_id": "Q4",
                        "case_version_id": "version-Q4",
                        "scenario": "similar_short",
                        "test_case": {"turns": [{"message": "question"}]},
                        "ground_truth": {"expected_response": body()},
                    }
                ],
                "cases": [
                    {
                        "case_id": "Q4",
                        "model_output": output,
                        "evaluation": {
                            "executed": True,
                            "category": "TP",
                            "observed_category": "TP",
                            "monitoring": metric,
                        },
                    }
                ],
            }
        )
    return {"runs": runs, "compatible": True}


def publish_settings():
    return Settings(
        _env_file=None,
        reader_dsn="unused",
        session_dsn="unused",
        langfuse_enabled=True,
        langfuse_public_key="test",
        langfuse_secret_key="test",
        langfuse_capture_content=True,
        langfuse_experiments_enabled=True,
    )


def test_existing_traces_link_to_same_dataset_stable_items_separate_runs():
    client, report = FakeLangfuse(), example_report()
    result = publish_report(publish_settings(), report, client=client, transport=client, restore=True)
    assert result["status"] == "verified" and result["linked_items"] == 2
    assert len(client.datasets) == 1 and client.items[0]["id"] == client.items[1]["id"]
    assert {link["trace_id"] for link in client.links} == {"baseline-trace", "optimized-trace"}
    assert len({link["run_name"] for link in client.links}) == 2
    correctness = [s for s in client.scores if s["name"] == "structured_correct"]
    assert len(correctness) == 2 and all(s["value"] is True for s in correctness)
    consistency = [s for s in client.scores if s["name"] == "baseline_consistency"]
    assert len(consistency) == 1 and consistency[0]["value"] is True
    original = [(s["score_id"], s["timestamp"]) for s in client.scores]
    client.scores.clear()
    publish_report(publish_settings(), report, client=client, transport=client, restore=True)
    assert [(s["score_id"], s["timestamp"]) for s in client.scores] == original
    assert not any("known_" in s["name"] for s in client.scores)


def test_new_native_context_is_verified_without_legacy_link_or_recovery():
    from smart_money_agent.langfuse_comparison import prepare_case

    client, report = FakeLangfuse(), example_report()
    client.api.dataset_run_items.create = lambda **kwargs: (_ for _ in ()).throw(
        AssertionError("LegacyLinkForbidden")
    )
    for run in report["runs"]:
        native = prepare_case(publish_settings(), run, run["dataset_manifest"][0], client=client)
        run["cases"][0]["evaluation"]["monitoring"]["experiment_v4"] = native
    result = publish_report(publish_settings(), report, client=client, transport=client)
    assert result["status"] == "verified" and result["linked_items"] == 2


def test_failed_execution_preserved_without_false_consistency_or_forced_quality():
    report, client = example_report(), FakeLangfuse()
    case = report["runs"][1]["cases"][0]
    case["model_output"] = {"status": "error", "code": "DATA_STALE", "meta": {"trace_id": "optimized-trace"}}
    case["evaluation"].update(category="TP", observed_category="FN", forced=True)
    result = publish_report(publish_settings(), report, client=client, transport=client, restore=True)
    assert result["linked_items"] == 2
    assert not any(s["name"] == "baseline_consistency" for s in client.scores)
    assert (
        next(
            s
            for s in client.scores
            if s["trace_id"] == "optimized-trace" and s["name"] == "structured_correct"
        )["value"]
        is False
    )
    report["runs"][1]["cases"][0]["evaluation"]["executed"] = False
    assert (
        publish_report(
            publish_settings(), report, client=FakeLangfuse(), transport=FakeLangfuse(), restore=True
        )["expected_items"]
        == 1
    )


def test_export_failure_reported_and_single_mode_has_no_consistency_score():
    report, client = example_report(), FakeLangfuse()
    report["runs"] = report["runs"][:1]
    result = publish_report(publish_settings(), report, client=client, transport=client, restore=True)
    assert result["linked_items"] == 1 and not any(s["name"] == "baseline_consistency" for s in client.scores)
    client.api.datasets.get = lambda *args: (_ for _ in ()).throw(
        ConnectionError("credential-should-not-leak")
    )
    result = publish_report(publish_settings(), report, client=client, transport=client, restore=True)
    assert result["status"] == "incomplete" and "credential-should-not-leak" not in json.dumps(result)
    assert paired_report(report)["pairs"][0]["comparison_available"] is False


def test_non_rag_only_run_has_explicit_not_applicable_export():
    report = example_report()
    for run in report["runs"]:
        run["dataset_manifest"][0]["scenario"] = "top_wallets"
    client = FakeLangfuse()
    result = publish_report(publish_settings(), report, client=client, transport=client, restore=True)
    assert result["status"] == "not_applicable" and not client.links


def test_interactive_same_question_same_batch_different_modes_share_dataset_item():
    client = FakeLangfuse()
    cfg = publish_settings()
    job = {
        "summary": {
            "input_fingerprint": "same-question",
            "batch_id": "same-batch",
            "trace_id": "trace-A",
            "observation_id": "root-A",
            "request_id": "request-A",
        },
        "input": {"message": "question"},
        "body": {"code": "OK"},
    }
    publish_interactive(client, cfg, job, transport=client)
    job = deepcopy(job)
    job["summary"].update(trace_id="trace-B", observation_id="root-B", request_id="request-B")
    publish_interactive(client, cfg.model_copy(update={"rag_mode": "optimized"}), job, transport=client)
    assert len(client.datasets) == 1 and client.items[0]["id"] == client.items[1]["id"]
    assert len({link["run_name"] for link in client.links}) == 2
    assert not client.scores and "expected_output" not in client.items[0]


def test_experiment_flag_requires_explicit_content_policy():
    with pytest.raises(ValueError, match="require enabled tracing and content capture"):
        Settings(_env_file=None, reader_dsn="unused", session_dsn="unused", langfuse_experiments_enabled=True)


async def test_six_rag_questions_actual_api_persist_monitoring_and_match_by_case(
    database, settings, wallets, tmp_path
):
    # Real API + SQL with the isolated fixture; no production or cloud endpoints.
    version = "monitoring-" + uuid4().hex
    await ex.setup(database["admin"])
    await ds.build(database["role"]("eval"), version, short=wallets[0], long=wallets[1])
    try:
        result = await suite.run_suite(
            database["role"]("eval"),
            version,
            settings,
            output_dir=tmp_path,
            questions="Q4,Q5,Q6,Q8,Q9,Q10",
            run_key="comparison-test",
        )
        assert result["complete"]
        report = json.loads((tmp_path / "comparison-test" / "report.json").read_text())
        assert len(report["rag_comparison"]["pairs"]) == 6
        for run in report["runs"]:
            assert run["created_at"]
            for case in run["cases"]:
                assert case["model_output"] is not None
                metric = case["evaluation"]["monitoring"]
                assert metric["request_ms"] > 0 and metric["telemetry_available"]
                assert metric["steps"] and metric["tokens"]["total"] is None
    finally:
        await ex.freeze(database["role"]("eval"), False)
