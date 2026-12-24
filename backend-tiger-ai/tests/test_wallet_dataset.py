"""Validate the frozen large corpus and evaluate both modes on the SAME snapshot."""

from collections import Counter
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
from importlib.resources import files
import json
import math
import os
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg
import pytest
import pytest_asyncio

from data_etl.models import WalletAggregate
from data_etl.pipeline import Pipeline
from data_etl.providers.mock import MockDuneProvider
from data_etl.settings import EtlSettings
from data_etl.synthetic import GROUPS, SEED, SHORT, STEADY, build_dataset
from smart_money_agent.api import create_app
from smart_money_agent.evaluation import Case, run_rounds
from smart_money_agent.questions import q4, legacy_steady as q6, LEGACY_RERANK as Q5

ROOT = Path(__file__).parents[1]
FIXTURES = files("data_etl").joinpath("fixtures")


def corpus():
    return json.loads(FIXTURES.joinpath("wallets.json").read_text())


def test_large_corpus_preserves_legacy_and_reproduces_exactly():
    legacy = json.loads(FIXTURES.joinpath("wallets_legacy_v1.json").read_text())
    rows = corpus()
    assert len(rows) == 1000 and rows[:27] == legacy and len(legacy) == 27
    assert len({(r["wallet_address"], r["window_days"]) for r in rows}) == 1000
    assert len({r["wallet_address"] for r in rows}) == 501
    assert Counter(r["window_days"] for r in rows) == {30: 501, 180: 499}
    generated, manifest, gold = build_dataset(legacy, SEED)
    assert generated == rows and manifest["group_record_counts"] == GROUPS
    assert gold == json.loads((ROOT / "evaluation/wallets_gold_v2.json").read_text())
    artifact = json.loads(FIXTURES.joinpath("wallets_manifest_v2.json").read_text())
    assert (
        artifact["wallets_sha256"]
        == hashlib.sha256(FIXTURES.joinpath("wallets.json").read_bytes()).hexdigest()
    )
    assert (
        artifact["legacy_file_sha256"]
        == hashlib.sha256(FIXTURES.joinpath("wallets_legacy_v1.json").read_bytes()).hexdigest()
    )
    assert (
        artifact["gold_sha256"]
        == hashlib.sha256((ROOT / "evaluation/wallets_gold_v2.json").read_bytes()).hexdigest()
    )
    observed = Counter({"legacy": 27})
    for membership in artifact["memberships"]:
        observed[membership["group"]] += len(membership["windows"])
    assert dict(observed) == GROUPS


def test_new_rows_have_consistent_metrics_features_and_windows():
    rows = corpus()
    by_wallet = {}
    for raw in rows:
        row = WalletAggregate.model_validate(raw)
        assert set(raw) == set(type(row).model_fields)
        if raw not in rows[:27]:
            assert row.active_days <= row.trade_count
        by_wallet.setdefault(row.wallet_address, {})[row.window_days] = row
        inputs = row.features.vector_inputs
        if inputs is not None:
            assert len(inputs) == 16
            assert abs(inputs[0] - Decimal(row.trade_count) / row.window_days) < Decimal("1e-9")
            assert abs(inputs[1] - Decimal(row.active_days) / row.window_days) < Decimal("1e-9")
            assert inputs[6] == row.token_count
            assert abs(
                inputs[8] - Decimal(row.winning_closes) / (row.winning_closes + row.losing_closes)
            ) < Decimal("1e-9")
            assert abs(inputs[9] - row.realized_pnl_sol / row.invested_capital_sol) < Decimal("1e-9")
            assert (
                inputs[3] >= inputs[2] and inputs[5] >= inputs[4] and inputs[14] <= Decimal(str(math.log(24)))
            )
            assert all(inputs[i] >= 0 for i in range(16) if i != 9)
            assert all(0 <= inputs[i] <= 1 for i in [1, 7, 8, 11, 15])
    for wallet, windows in by_wallet.items():
        if wallet in {r["wallet_address"] for r in rows[:27]} or len(windows) != 2:
            continue
        a, b = windows[30], windows[180]
        for field in [
            "trade_count",
            "token_count",
            "active_days",
            "winning_closes",
            "losing_closes",
            "invested_capital_sol",
        ]:
            assert getattr(b, field) >= getattr(a, field)
    for target in [SHORT, STEADY]:
        assert set(by_wallet[target]) == {30, 180}
        assert all(r.features.vector_inputs is not None and r.eligible for r in by_wallet[target].values())
    assert by_wallet[SHORT][30].realized_pnl_sol == 420
    assert by_wallet[SHORT][180].realized_pnl_sol == 1800
    assert by_wallet[SHORT][30].token_count == 34 and by_wallet[SHORT][30].trade_count != 34


def test_gold_is_latent_family_metadata_not_ingestion_instructions():
    rows = corpus()
    gold = json.loads((ROOT / "evaluation/wallets_gold_v2.json").read_text())
    assert [q["question_id"] for q in gold["queries"]] == ["Q4", "Q6"]
    for query in gold["queries"]:
        assert len(query["relevant_wallets"]) == 110
        assert Counter(w["grade"] for w in query["relevant_wallets"]) == {1: 90, 2: 20}
        assert query["target_wallet"] not in {w["wallet_address"] for w in query["relevant_wallets"]}
    for row in rows:
        assert not {"gold", "grade", "family", "group", "relevance_grade"} & row.keys()
        assert set(row["features"]) == {"vector_inputs", "missing_reasons"}
    assert gold["q5"]["fixed_candidate_list"] is False


async def test_default_provider_has_1000_rows_and_complete_pagination():
    provider = MockDuneProvider()
    assert len(provider.rows) == 1000
    now = datetime.now(timezone.utc)
    execution = await provider.execute_query("wallet_metrics", now)
    cursor = None
    collected = []
    pages = 0
    while True:
        page = await provider.get_results(execution, cursor, 100)
        assert page.total_rows == 1000 and page.execution_id == execution
        collected.extend(page.rows)
        pages += 1
        cursor = page.next_cursor
        if cursor is None:
            break
    assert pages == 10 and len(collected) == 1000


@pytest_asyncio.fixture(scope="module")
async def large_snapshot(database):
    async with await psycopg.AsyncConnection.connect(database["admin"], autocommit=True) as conn:
        previous = (
            await (
                await conn.execute("SELECT batch_id FROM smart_money.active_snapshot WHERE singleton")
            ).fetchone()
        )[0]
    try:
        settings = EtlSettings(_env_file=None, database_dsn=database["role"]("etl"))
        batch = await Pipeline(settings, MockDuneProvider()).run()
        assert await Pipeline(settings, MockDuneProvider()).run() == batch
        # A prior v3 suite may have published this identical corpus, then restored
        # another pointer. Idempotent ETL reuses the batch without reactivating it.
        async with await psycopg.AsyncConnection.connect(database["admin"], autocommit=True) as conn:
            await conn.execute("UPDATE smart_money.active_snapshot SET batch_id=%s WHERE singleton", (batch,))
        yield batch
    finally:
        async with await psycopg.AsyncConnection.connect(database["admin"], autocommit=True) as conn:
            await conn.execute(
                "UPDATE smart_money.active_snapshot SET batch_id=%s WHERE singleton", (previous,)
            )


async def test_large_snapshot_and_legacy_coexist_without_duplicates(database, large_snapshot):
    async with await psycopg.AsyncConnection.connect(database["admin"]) as conn:
        counts = dict(
            await (
                await conn.execute(
                    "SELECT batch_id::text,count(*) FROM smart_money.wallet_metrics WHERE batch_id=ANY(%s::uuid[]) GROUP BY batch_id",
                    ([database["batch"], large_snapshot],),
                )
            ).fetchall()
        )
        assert counts[database["batch"]] == 27 and counts[large_snapshot] == 1000
        row = (
            await (
                await conn.execute(
                    "SELECT quality_report FROM smart_money.data_batches WHERE batch_id=%s", (large_snapshot,)
                )
            ).fetchone()
        )[0]
        assert row["metric_rows"] == 1000 and row["wallets"] == 501 and len(row["scaler"]) == 32
        assert 0 < row["vector_rows"] < 1000
        for wallet, window in [(SHORT, 30), (STEADY, 180)]:
            assert (
                await (
                    await conn.execute(
                        "SELECT vector_norm(behavior_vector)>0 FROM smart_money.wallet_vectors WHERE batch_id=%s AND wallet_address=%s AND window_days=%s",
                        (large_snapshot, wallet, window),
                    )
                ).fetchone()
            )[0]


@asynccontextmanager
async def app_client(settings, enabled):
    app = create_app(settings.model_copy(update={"rag_optimization_enabled": enabled}))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test", headers={"x-api-key": "test-a"}
        ) as client,
    ):
        yield client


def relevance(questions, gold):
    output = {}
    for query in gold["queries"]:
        question = next(q for q in questions if q["question_id"] == query["question_id"])
        items = question["answer"]["data"]["items"]
        grades = {w["wallet_address"]: w["grade"] for w in query["relevant_wallets"]}
        observed = [grades.get(i["wallet_address"], 0) for i in items]
        ideal = sorted(grades.values(), reverse=True)[:5]
        dcg = sum((2**g - 1) / math.log2(i + 2) for i, g in enumerate(observed))
        idcg = sum((2**g - 1) / math.log2(i + 2) for i, g in enumerate(ideal))
        output[query["question_id"]] = {
            "returned": len(items),
            "relevant_count": sum(g > 0 for g in observed),
            "precision_at_5": sum(g > 0 for g in observed) / 5,
            "ndcg_at_5": dcg / idcg,
            "grades": observed,
            "annotation": "synthetic latent-family relevance, not human-reviewed chain truth",
        }
    return output


async def test_1000_record_paired_rag_evaluation(settings, database, large_snapshot):
    cases = [Case.model_validate(c) for c in json.loads((ROOT / "evaluation/rag_cases_v2.json").read_text())]
    gold = json.loads((ROOT / "evaluation/wallets_gold_v2.json").read_text())
    async with await psycopg.AsyncConnection.connect(database["admin"]) as conn:
        dataset_quality = (
            await (
                await conn.execute(
                    "SELECT quality_report FROM smart_money.data_batches WHERE batch_id=%s", (large_snapshot,)
                )
            ).fetchone()
        )[0]
    reports = []
    quality = []
    for enabled in [False, True]:
        async with app_client(settings, enabled) as client:
            report = await run_rounds(
                client,
                database["role"]("eval"),
                {
                    "model_mode": "mock",
                    "reasoner_model_id": "offline-stub-v1",
                    "rag_mode": "optimized" if enabled else "baseline",
                    "rag_optimization_enabled": enabled,
                    "rag_candidate_limit": 20,
                    "rag_min_style_similarity": 0.35,
                    "assurance": "contract_smoke",
                    "policy_version": "metrics4-filter-v1",
                    "reviewed_dataset_version": "synthetic-family-gold-v2-not-human-reviewed",
                },
                "wallets-1000-" + uuid4().hex,
                rounds=1,
                cases=cases,
                dataset_version="wallets-1000-q456-v2",
                compare_to_group_id=reports[0]["group_run_id"] if reports else None,
            )
        assert report["score_summary"]["passed_questions"] == 3, report
        reports.append(report)
        quality.append(relevance(report["rounds"][0]["question_scores"], gold))
    output = os.environ.get("SM_WALLET_DATASET_REPORT")
    if output:
        Path(output).write_text(
            json.dumps(
                {
                    "dataset_version": "wallets-1000-v2",
                    "batch_id": large_snapshot,
                    "dataset_quality": dataset_quality,
                    "facts": "synthetic",
                    "model": "MockModel; real PostgreSQL/pgvector and actual API/ETL, not live Jev/GLM",
                    "baseline": reports[0],
                    "optimized": reports[1],
                    "family_relevance": {"baseline": quality[0], "optimized": quality[1]},
                    "quality_improvement_asserted": False,
                    "note": "All measured gains/regressions are reported; no best-mode assertion or score tuning on this evaluation",
                },
                ensure_ascii=False,
                indent=2,
            )
        )


@pytest.mark.parametrize("enabled", [False, True])
async def test_large_corpus_supports_all_nine_business_questions(settings, large_snapshot, enabled):
    questions = [
        "最近30天，Solana上收益最好的5个交易高手是谁？",
        "最近180天，Solana上收益最好的5个交易高手是谁？",
        f"{SHORT}这个钱包最近30天和180天的表现有什么区别？",
        q4(),
        Q5,
        q6(),
        "这个钱包最近赚了420 SOL，胜率58%，交易了34种币，表现究竟怎么样？",
        f"{STEADY}这个钱包有哪些值得关注的特点？请用3点概括它的收益表现、交易活跃度和需要注意的地方。",
        "帮我挑10个近30天盈利、胜率 > 60%、交易≥30次的高手，做成观察清单",
    ]
    session = str(uuid4())
    answers = []
    async with app_client(settings, enabled) as client:
        for question in questions:
            response = await client.post(
                "/v1/chat", json={"request_id": str(uuid4()), "session_id": session, "message": question}
            )
            answer = response.json()
            assert response.status_code == 200 and answer["code"] == "OK", answer
            assert answer["meta"]["batch_id"] == large_snapshot and answer["meta"]["is_mock"]
            answers.append(answer)
    for index in [0, 1]:
        items = answers[index]["data"]["items"]
        assert len(items) == 5
        pnls = [Decimal(item["pnl_sol"]) for item in items]
        assert pnls == sorted(pnls, reverse=True)
    compare = answers[2]["data"]["items"]
    assert [(item["window_days"], Decimal(item["pnl_sol"])) for item in compare] == [
        (30, Decimal(420)),
        (180, Decimal(1800)),
    ]
    assert answers[4]["meta"]["source_request_id"] == answers[3]["request_id"]
    assert answers[4]["meta"]["window_days"] == 30 and answers[5]["meta"]["window_days"] == 180
    # Q7's ambiguous "this wallet" follows Q6: use its verified E2/180D facts,
    # never turn the user's self-reported 420/58%/34 tokens into SQL truth.
    evaluated = answers[6]["data"]["items"][0]
    assert evaluated["wallet_address"] == STEADY and Decimal(evaluated["pnl_sol"]) == 1200
    assert [p["category"] for p in answers[7]["analysis"]["summary_points"]] == [
        "performance",
        "activity",
        "caution",
    ]
    watch = answers[8]["data"]["items"]
    assert len(watch) == 10
    assert all(
        Decimal(i["pnl_sol"]) > 0 and Decimal(i["win_rate"]) > Decimal(".6") and i["trade_count"] >= 30
        for i in watch
    )
