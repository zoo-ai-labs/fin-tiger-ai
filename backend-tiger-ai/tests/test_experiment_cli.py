"""Frozen SQL gold -> real chat API -> persistent custom business metrics."""

from contextlib import asynccontextmanager
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import asyncio
import httpx
import psycopg
import pytest

from data_etl.pipeline import Pipeline
from data_etl.settings import EtlSettings
from data_etl.providers.base import SourceError
from smart_money_agent import dataset_cli as ds
from smart_money_agent import experiment_cli as ex
from smart_money_agent.eval_config import evidence


def case(qid="Q1"):
    return {
        "case_id": qid,
        "scenario": "metric_definitions" if qid == "Q7" else "unknown" if qid == "Q13" else "top_wallets",
        "ground_truth": {
            "expected_response": {
                "status": "ok",
                "code": "OK",
                "scenario": "top_wallets",
                "intent": "rank_query",
                "meta": {"batch_id": "b", "window_days": 30, "requested_count": 1, "returned_count": 1},
                "data": {
                    "kind": "wallet_rank",
                    "items": [
                        {
                            "wallet_address": "a",
                            "rank": 1,
                            "pnl_sol": "100.00",
                            "roi": None,
                            "win_rate": "0.7",
                            "trade_count": 2,
                        }
                    ],
                },
            }
        },
    }


def answer(row):
    return deepcopy(row["ground_truth"]["expected_response"])


@pytest.mark.parametrize(
    "mutation,label",
    [
        ("correct", "TP"),
        ("numeric_string", "TP"),
        ("wrong", "FP"),
        ("missing", "FP"),
        ("null_zero", "FP"),
        ("empty", "FN"),
        ("no_data", "FN"),
        ("error", "FN"),
        ("non_object", "FN"),
        ("missing_items", "FP"),
    ],
)
def test_grade_structured_boundary(mutation, label):
    row = case()
    output = answer(row)
    if mutation == "numeric_string":
        output["data"]["items"][0]["pnl_sol"] = "100"
    if mutation == "wrong":
        output["data"]["items"][0]["pnl_sol"] = "101"
    if mutation == "missing":
        del output["data"]["items"][0]["trade_count"]
    if mutation == "null_zero":
        output["data"]["items"][0]["roi"] = "0"
    if mutation == "empty":
        output["data"]["items"] = []
    if mutation == "no_data":
        output["data"] = None
    if mutation == "error":
        output["status"] = "error"
    if mutation == "non_object":
        output = []
    if mutation == "missing_items":
        del output["data"]["items"]
    assert ex.grade(row, output)["category"] == label


def test_text_is_ignored_but_order_and_partial_numeric_facts_are_checked():
    row = case()
    output = answer(row)
    output.update(
        message="任意文字", analysis={"summary": "另一种说法"}, status="partial", code="MODEL_UNAVAILABLE"
    )
    assert ex.grade(row, output)["category"] == "TP"
    row["ground_truth"]["expected_response"]["data"]["items"].append(
        {**output["data"]["items"][0], "wallet_address": "b", "rank": 2}
    )
    output = answer(row)
    output["data"]["items"].reverse()
    assert ex.grade(row, output)["category"] == "FP"


def test_forced_labels_retain_observed_judgement_and_undefined_metrics():
    q7 = ex.grade(case("Q7"), None, http_status=500)
    q10 = ex.grade(case("Q13"), {"status": "unknown", "code": "UNKNOWN_INTENT", "data": None})
    assert (q7["category"], q7["observed_category"], q7["forced"]) == ("TP", "FN", True)
    assert (q10["category"], q10["observed_category"], q10["forced"]) == ("FN", "TN", True)
    values = [ex.grade(case(), answer(case())) for _ in range(8)] + [q7, q10]
    metrics = ex.summary(values)
    assert metrics["TP"] == 9 and metrics["FN"] == 1 and metrics["TN"] == 0
    assert metrics["accuracy"] == 0.9 and metrics["precision"] == 1 and metrics["recall"] == 0.9
    assert metrics["f1"] == pytest.approx(18 / 19)
    assert ex.summary([q10])["precision"] is None
    assert ex.summary([])["accuracy"] is None


@pytest.mark.parametrize("raw,expected", [("all", 13), ("Q1,Q3", 2), ("1,3", 2), ("Q10", 1)])
def test_question_filter(raw, expected):
    assert len(ex.question_ids(raw)) == expected


@pytest.mark.parametrize("raw", ["", "Q0", "Q14", "Q1,Q1", "1,Q1", "abc"])
def test_invalid_question_filter(raw):
    with pytest.raises(ValueError):
        ex.question_ids(raw)


async def test_sync_disabled_before_database_or_provider():
    provider = AsyncMock()
    with pytest.raises(SourceError, match="ETL_SYNC_ENABLED"):
        await Pipeline(EtlSettings(database_dsn="not-a-dsn", sync_enabled=False), provider).run()
    provider.execute_query.assert_not_called()


@pytest.fixture
async def frozen_dataset(database, wallets, settings):
    version = "experiment-" + uuid4().hex
    await ex.setup(database["admin"])
    await ex.setup(database["admin"])
    await ds.build(database["role"]("eval"), version, short=wallets[0], long=wallets[1])
    await ex.freeze(database["role"]("eval"))
    try:
        yield version
    finally:
        await ex.freeze(database["role"]("eval"), False)


async def test_durable_freeze_blocks_fetch_and_inflight_publication(database, frozen_dataset):
    provider = AsyncMock()
    etl = Pipeline(EtlSettings(database_dsn=database["role"]("etl")), provider)
    with pytest.raises(SourceError, match="frozen"):
        await etl.run()
    provider.execute_query.assert_not_called()
    async with await ds.connect(database["admin"]) as conn:
        with pytest.raises(psycopg.errors.RaiseException, match="frozen"):
            await conn.execute("UPDATE smart_money.active_snapshot SET batch_id=batch_id WHERE singleton")
    # Simulate a fetch started before freeze; publishing checks again under the shared lock.
    from fixture_data import RegressionDuneProvider
    from datetime import datetime, timezone

    etl.provider = RegressionDuneProvider()
    now = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    data, execution = await etl._fetch(now)
    with pytest.raises(SourceError, match="frozen"):
        await etl._publish(now, data, execution)
    await ex.freeze(database["role"]("eval"), False)
    assert await etl.run() == database["batch"]


async def test_pair_two_rounds_real_api_and_persisted_metrics(database, settings, frozen_dataset):
    dsn = database["role"]("eval")
    key = "pair-" + uuid4().hex
    planned = await ex.plan(dsn, frozen_dataset, settings, run_key=key, rounds=2)
    assert len(planned["runs"]) == 4
    for run in planned["runs"]:
        result = await ex.execute(dsn, run["run_id"], settings)
        assert result["status"] == "completed"
    report = await ex.report(dsn, group_key=key)
    for run in report["runs"]:
        for row in run["cases"]:
            expected = "FN" if row["case_id"] == "Q13" else "TP"
            if row["case_id"] in {"Q6", "Q8"} and run["config_snapshot"]["mode"] == "baseline":
                assert row["status"] in {"TP", "FP"}
            else:
                assert row["status"] == expected, (row["case_id"], row["evaluation"])
        overall = next(s["metrics"] for s in run["summaries"] if s["scope_key"] == "overall")
        assert overall["TP"] + overall["FP"] == 12 and overall["FN"] == 1 and overall["forced_count"] == 2
        assert overall["executed_count"] == 13
    for mode in ("baseline", "optimized"):
        agg = report["aggregate"][mode]
        assert agg["completed_rounds"] == 2 and agg["metrics"]["total"] == 26
        assert agg["metrics"]["TP"] + agg["metrics"]["FP"] == 24 and agg["metrics"]["FN"] == 2
    async with await ds.connect(dsn) as conn:
        rows = await ds.select(
            conn,
            "SELECT compare_to_run_id::text FROM smart_money.eval_runs WHERE run_id=%s",
            (planned["runs"][1]["run_id"],),
        )
    assert rows[0]["compare_to_run_id"] == planned["runs"][0]["run_id"]
    with pytest.raises(ValueError, match="immutable"):
        await ex.execute(dsn, planned["runs"][0]["run_id"], settings)


async def test_subset_and_invalid_configuration_do_not_consume_run(database, settings, frozen_dataset):
    dsn = database["role"]("eval")
    key = "subset-" + uuid4().hex
    planned = await ex.plan(dsn, frozen_dataset, settings, run_key=key, mode="baseline", questions="Q1,Q3")
    run_id = planned["runs"][0]["run_id"]
    changed = settings.model_copy(update={"router_timeout": settings.router_timeout + 1})
    with pytest.raises(ValueError, match="configuration"):
        await ex.execute(dsn, run_id, changed)
    before = await ex.report(dsn, run_id=run_id)
    assert before["runs"][0]["status"] == "planned"
    assert await ex.execute(dsn, run_id, settings)
    after = await ex.report(dsn, run_id=run_id)
    assert [c["case_id"] for c in after["runs"][0]["cases"]] == ["Q1", "Q3"]
    assert after["aggregate"]["baseline"]["metrics"]["TP"] == 2
    with pytest.raises(Exception):  # unique run_key; no silent overwrite
        await ex.plan(dsn, frozen_dataset, settings, run_key=key, mode="baseline", questions="Q1,Q3")


async def test_not_frozen_preflight_rejects(database, settings, frozen_dataset):
    await ex.freeze(database["role"]("eval"), False)
    with pytest.raises(ValueError, match="Freeze"):
        await ex.plan(database["role"]("eval"), frozen_dataset, settings, run_key="not-frozen")


async def test_api_failures_continue_and_missing_fields_are_fp(
    database, settings, frozen_dataset, monkeypatch
):
    planned = await ex.plan(
        database["role"]("eval"),
        frozen_dataset,
        settings,
        run_key="fail-" + uuid4().hex,
        mode="baseline",
        questions="Q1,Q2,Q3,Q7,Q13",
    )
    dataset = await ds.export(database["role"]("eval"), frozen_dataset)
    by_message = {r["test_case"]["turns"][0]["message"]: r for r in dataset["cases"]}

    async def handler(request):
        if request.method == "GET":
            return httpx.Response(
                200, json={"evaluation_config": evidence(settings), "batch_id": dataset["batch_id"]}
            )
        import json

        q = by_message[json.loads(request.content)["message"]]
        body = answer(q)
        if q["case_id"] == "Q1":
            return httpx.Response(500, json={"error": "controlled"})
        if q["case_id"] == "Q2":
            del body["data"]["items"][0]["pnl_sol"]
        if q["case_id"] == "Q3":
            raise httpx.ReadTimeout("controlled")
        return httpx.Response(200, json=body)

    @asynccontextmanager
    async def fake_client(*a, **k):
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler), base_url="http://127.0.0.1"
        ) as client:
            yield client

    monkeypatch.setattr(ex, "api_client", fake_client)
    result = await ex.execute(database["role"]("eval"), planned["runs"][0]["run_id"], settings)
    assert result["metrics"]["TP"] == 1 and result["metrics"]["FP"] == 1 and result["metrics"]["FN"] == 3
    assert result["metrics"]["executed_count"] == 5


async def test_interruption_keeps_fixed_denominator(database, settings, frozen_dataset, monkeypatch):
    planned = await ex.plan(
        database["role"]("eval"),
        frozen_dataset,
        settings,
        run_key="interrupted-" + uuid4().hex,
        mode="baseline",
        questions="Q1,Q7,Q13",
    )
    dataset = await ds.export(database["role"]("eval"), frozen_dataset)

    async def handler(request):
        if request.method == "GET":
            return httpx.Response(
                200, json={"evaluation_config": evidence(settings), "batch_id": dataset["batch_id"]}
            )
        raise asyncio.CancelledError()

    @asynccontextmanager
    async def fake_client(*a, **k):
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler), base_url="http://127.0.0.1"
        ) as client:
            yield client

    import asyncio

    monkeypatch.setattr(ex, "api_client", fake_client)
    with pytest.raises(asyncio.CancelledError):
        await ex.execute(database["role"]("eval"), planned["runs"][0]["run_id"], settings)
    report = await ex.report(database["role"]("eval"), run_id=planned["runs"][0]["run_id"])
    run = report["runs"][0]
    assert run["status"] == "interrupted" and len(run["cases"]) == 3
    assert report["aggregate"]["baseline"]["metrics"]["total"] == 3
    assert report["aggregate"]["baseline"]["interrupted_rounds"] == 1
    assert report["aggregate"]["baseline"]["valid_for_comparison"] is False
    metrics = next(s["metrics"] for s in run["summaries"] if s["scope_key"] == "overall")
    assert (
        metrics["total"] == 3 and metrics["TP"] == 1 and metrics["FN"] == 2 and metrics["executed_count"] == 0
    )


async def test_wrong_service_mode_fails_before_any_question(database, settings, frozen_dataset, monkeypatch):
    dsn = database["role"]("eval")
    planned = await ex.plan(
        dsn,
        frozen_dataset,
        settings,
        run_key="external-" + uuid4().hex,
        mode="optimized",
        questions="Q3",
        transport="external",
    )
    dataset = await ds.export(dsn, frozen_dataset)
    calls = []

    async def handler(request):
        calls.append(request.method)
        return httpx.Response(
            200, json={"evaluation_config": evidence(settings), "batch_id": dataset["batch_id"]}
        )

    @asynccontextmanager
    async def fake_client(*a, **k):
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler), base_url="http://127.0.0.1"
        ) as client:
            yield client

    monkeypatch.setattr(ex, "api_client", fake_client)
    with pytest.raises(ValueError, match="readiness"):
        await ex.execute(dsn, planned["runs"][0]["run_id"], settings, base_url="http://127.0.0.1:8000")
    assert calls == ["GET"]
    report = await ex.report(dsn, run_id=planned["runs"][0]["run_id"])
    assert report["runs"][0]["status"] == "planned"


def test_q6_alternative_representatives_check_pool_metrics_not_reference_identity():
    row = case("Q6")
    gold = row["ground_truth"]["expected_response"]
    gold.update(scenario="diverse_wallets", intent="similar_wallet")
    pool = [{**gold["data"]["items"][0], "wallet_address": a} for a in ["a", "b", "c", "d"]]
    for item in pool:
        del item["rank"]
    gold["data"] = {"kind": "diverse_wallets", "items": [{**pool[0], "rank": 1}]}
    row["ground_truth"]["constraints"] = {
        "original_top20": pool,
        "available_wallets": ["a", "b", "c", "d"],
        "max_representatives": 3,
        "reference_selection": "profit_order_example_not_unique_gold",
    }
    output = answer(row)
    output["meta"]["rag_mode"] = "optimized"
    item = {
        **pool[-1],
        "rank": 1,
        "pnl_rank": 4,
        "features": [{"name": key, "value": pool[-1][key]} for key in ex.FOUR],
    }
    output["data"]["items"] = [item]
    assert ex.grade(row, output, mode="optimized")["category"] == "TP"
    item["features"][0]["value"] = "999"
    assert ex.grade(row, output, mode="optimized")["category"] == "FP"
    item["wallet_address"] = "outside-pool"
    assert ex.grade(row, output, mode="optimized")["category"] == "FP"


async def test_cli_subset_roundtrip(database, settings, frozen_dataset, tmp_path):
    import sys

    config_file = tmp_path / "agent.env"
    # Only a temporary test DB; do not put real credentials in fixtures.
    config_file.write_text(
        "AGENT_PRINCIPAL_RATE_PER_MINUTE=10000\nAGENT_IP_RATE_PER_MINUTE=10000\nAGENT_READER_DSN="
        + database["role"]("reader")
        + "\nAGENT_SESSION_DSN="
        + database["role"]("session")
        + "\nEVAL_DATABASE_DSN="
        + database["role"]("eval")
        + "\n"
    )
    import subprocess
    import os

    env = os.environ.copy()
    for key in list(env):
        if key.startswith("AGENT_") or key == "EVAL_DATABASE_DSN":
            env.pop(key)
    key = "cli-" + uuid4().hex
    output = tmp_path / "result.json"
    result = await asyncio.to_thread(
        subprocess.run,
        [
            sys.executable,
            "-m",
            "smart_money_agent.experiment_cli",
            "run",
            "--env-file",
            str(config_file),
            "--dataset-version",
            frozen_dataset,
            "--run-key",
            key,
            "--mode",
            "baseline",
            "--questions",
            "Q1,Q3",
            "--in-process",
            "--output",
            str(output),
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    import json

    data = json.loads(output.read_text())
    assert data["aggregate"]["baseline"]["metrics"]["TP"] == 2, data


def test_configuration_evidence_detects_endpoint_change_without_credentials(settings):
    from smart_money_agent.eval_config import evidence

    original = evidence(settings)
    changed = evidence(settings.model_copy(update={"router_base_url": "https://changed.example/v1"}))
    assert original["router_base_url_hash"] != changed["router_base_url_hash"]
    assert "reader_dsn" not in original and "api_keys" not in original and "router_api_key" not in original


def test_v2_q6_requires_the_unique_ordered_gold_not_any_pool_wallet():
    row=case('Q6')
    row['scenario']='diverse_wallets'
    gold=row['ground_truth']['expected_response']
    gold.update(scenario='diverse_wallets',intent='similar_wallet')
    gold['data']['kind']='diverse_wallets'
    row['ground_truth']['constraints']={'reference_selection':'mmr_greedy_unique_ordered_gold_v2'}
    output=answer(row)
    output['meta']['rag_mode']='optimized'
    assert ex.grade(row,output,mode='optimized')['category']=='TP'
    output['data']['items'][0]['wallet_address']='another-valid-pool-wallet'
    assert ex.grade(row,output,mode='optimized')['category']=='FP'


def test_v2_q9_matches_labels_values_and_per_axis_count():
    row=case('Q9')
    row['scenario']='similar_per_metric'
    gold=row['ground_truth']['expected_response']
    gold.update(scenario='similar_per_metric',intent='similar_wallet')
    gold['meta'].update(requested_count=12,per_metric_limit=3)
    gold['data']['kind']='metric_nearest_wallets'
    gold['data']['items'][0].update(matched_metrics=['pnl_sol','roi'],metric_differences={'pnl_sol':'0','roi':'0.01'})
    output=answer(row)
    output['meta']['rag_mode']='optimized'
    assert ex.grade(row,output,mode='optimized')['category']=='TP'
    for fault in ['labels','difference','per_axis']:
        bad=deepcopy(output)
        if fault=='labels':
            bad['data']['items'][0]['matched_metrics']=['pnl_sol']
        elif fault=='difference':
            bad['data']['items'][0]['metric_differences']['roi']='0.02'
        else:
            bad['meta']['per_metric_limit']=1
        assert ex.grade(row,bad,mode='optimized')['category']=='FP'


def test_business_four_bucket_summary_with_tn_and_nonzero_errors():
    values=[{'category':category,'forced':False,'observed_category':category}
            for category in ['TP','TP','TP','FP','FP','FN','TN']]
    result=ex.summary(values)
    assert (result['TP'],result['FP'],result['FN'],result['TN'])==(3,2,1,1)
    assert result['accuracy']==pytest.approx(4/7)
    assert result['precision']==pytest.approx(3/5)
    assert result['recall']==pytest.approx(3/4)
    assert result['f1']==pytest.approx(2/3)
