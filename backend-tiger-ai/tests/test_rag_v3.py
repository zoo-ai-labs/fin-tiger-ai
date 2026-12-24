"""Current v3 numbering: Q4 short, Q5 generic 180D, Q6 Top20 diversity.

Older v2 suites deliberately remain regression coverage for legacy reranking/steady.
"""

# ruff: noqa: F811
import json
import math
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg
import pytest
from psycopg.rows import dict_row

from smart_money_agent.api import create_app
from smart_money_agent.errors import ModelFailure, PlanRejected
from smart_money_agent.llm.providers import MockModel
from smart_money_agent.models import BusinessRoute
from smart_money_agent.questions import q4, q5, q6, SHORT_WALLET, STEADY_WALLET
from smart_money_agent.routing import scenario_for
from smart_money_agent.security.tool_gate import Scope
from smart_money_agent.diversity import catalog_for, validate_summary
import pytest_asyncio
from data_etl.pipeline import Pipeline
from data_etl.providers.mock import MockDuneProvider
from data_etl.settings import EtlSettings
from test_rag_cases import repository, stage_batch  # noqa: F401


@pytest_asyncio.fixture(scope="module")
async def large_snapshot(database):
    async with await psycopg.AsyncConnection.connect(database["admin"], autocommit=True) as conn:
        previous = (
            await (
                await conn.execute("SELECT batch_id FROM smart_money.active_snapshot WHERE singleton")
            ).fetchone()
        )[0]
    try:
        batch = await Pipeline(
            EtlSettings(_env_file=None, database_dsn=database["role"]("etl")), MockDuneProvider()
        ).run()
        async with await psycopg.AsyncConnection.connect(database["admin"], autocommit=True) as conn:
            await conn.execute("UPDATE smart_money.active_snapshot SET batch_id=%s WHERE singleton", (batch,))
        yield batch
    finally:
        async with await psycopg.AsyncConnection.connect(database["admin"], autocommit=True) as conn:
            await conn.execute(
                "UPDATE smart_money.active_snapshot SET batch_id=%s WHERE singleton", (previous,)
            )


@pytest.mark.parametrize(
    "message,scenario,window",
    [
        (q4(), "similar_short", 30),
        (q5(), "similar_long", 180),
        (q6(), "diverse_wallets", 30),
    ],
)
def test_v3_question_routing(message, scenario, window):
    assert scenario_for(message) == scenario
    assert BusinessRoute(intent="similar_wallet", scenario=scenario, window_days=window)


async def request(settings, enabled, chat, message, **kwargs):
    app = create_app(settings.model_copy(update={"rag_optimization_enabled": enabled}))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test", headers={"x-api-key": "test-a"}
        ) as client:
            return (await chat(client, message, **kwargs)).json()


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("question,target,window", [(q4(), SHORT_WALLET, 30), (q5(), STEADY_WALLET, 180)])
async def test_v3_target_and_all_group_evidence(
    settings, large_snapshot, chat, enabled, question, target, window
):
    body = await request(settings, enabled, chat, question)
    assert body["code"] == "OK", body
    assert body["meta"]["batch_id"] == large_snapshot
    assert body["meta"]["window_days"] == window
    assert body["data"]["target"]["wallet_address"] == target
    items = body["data"]["items"]
    assert 0 < len(items) <= 5 and target not in {i["wallet_address"] for i in items}
    assert set(body["analysis"]["evidence_ids"]) == {i["evidence_id"] for i in items} | {
        body["data"]["target"]["evidence_id"]
    }
    assert body["meta"]["returned_count"] == len(items)  # target is not a retrieved candidate


@pytest.mark.parametrize("enabled", [False, True])
async def test_v3_top20_mmr_matches_independent_reference(settings, database, large_snapshot, chat, enabled):
    body = await request(settings, enabled, chat, q6())
    assert body["code"] == "OK", body
    assert body["scenario"] == "diverse_wallets"
    assert body["data"]["kind"] == "diverse_wallets" and body["data"]["target"] is None
    async with await psycopg.AsyncConnection.connect(database["admin"], row_factory=dict_row) as conn:
        pool = await (
            await conn.execute(
                "SELECT m.wallet_address::text AS address,m.realized_pnl_sol,v.trusted,v.feature_version,b.feature_version expected_version,"
                "subvector(v.behavior_vector,1,3)::text AS vector "
                "FROM (SELECT * FROM smart_money.wallet_metrics WHERE batch_id=%s AND window_days=30 AND eligible AND NOT is_blocked "
                "ORDER BY realized_pnl_sol DESC,wallet_address LIMIT 20) m "
                "LEFT JOIN smart_money.wallet_vectors v USING(batch_id,wallet_address,window_days) "
                "JOIN smart_money.data_batches b USING(batch_id) ORDER BY m.realized_pnl_sol DESC,m.wallet_address",
                (large_snapshot,),
            )
        ).fetchall()
    available = [
        (rank, r, json.loads(r["vector"]))
        for rank, r in enumerate(pool, 1)
        if r["trusted"] and r["feature_version"] == r["expected_version"]
    ]

    def dist(a, b):
        return math.sqrt(sum((x - y) ** 2 for x, y in zip(a[2], b[2])))

    scale = max(dist(a, b) for a in available for b in available)
    chosen = []
    scores = []
    while len(chosen) < 3:
        options = []
        for a in available:
            if a in chosen:
                continue
            d = min(dist(a, b) / scale if scale else 0 for b in chosen) if chosen else 1
            if enabled and chosen and d < 0.15:
                continue
            score = 0.5 * (21 - a[0]) / 20 + 0.5 * d if enabled else (21 - a[0]) / 20
            options.append((score, a))
        if not options:
            break
        options.sort(key=lambda x: (-x[0], x[1][0], x[1][1]["address"]))
        score, selected = options[0]
        chosen.append(selected)
        scores.append(score)
    items = body["data"]["items"]
    assert [i["wallet_address"] for i in items] == [a[1]["address"] for a in chosen]
    assert [float(i["selection_score"]) for i in items] == pytest.approx(scores, abs=1e-6)
    diag = body["meta"]["diversity_diagnostics"]
    assert diag["pool_count"] == 20 and diag["style_axes"] == [1, 2, 3]
    assert diag["available_count"] == len(available) and diag["returned_count"] == len(items)
    assert set(body["analysis"]["evidence_ids"]) == {i["evidence_id"] for i in items}
    assert body["analysis"]["summary"].count("。") == 2
    assert diag["explanation_policy"] == "win-pnl-first-two-sentences-v1"
    assert not any(word in body["analysis"]["summary"] for word in ["日均交易频率", "活跃日占比", "持有时间中位数"])
    report_path = Path("reports/rag-v3-modes-evaluation.json")
    report = json.loads(report_path.read_text()) if report_path.exists() else {}
    report["optimized" if enabled else "baseline"] = {
        "assurance": "synthetic_data_mock_model",
        "batch_id": large_snapshot,
        "question": q6(),
        "response": body,
        "checks": {"top20_membership": True, "independent_mmr": True, "complete_evidence": True},
    }
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


@pytest.mark.parametrize("parameters", [{"window_days": 180}, {"limit": 20}, {"min_pnl": "0"}])
async def test_v3_diversity_rejects_scope_changes(settings, chat, parameters):
    result = await request(settings, True, chat, q6(), parameters=parameters)
    assert result["code"] == "NEEDS_CLARIFICATION"


@pytest.mark.parametrize("enabled", [False, True])
async def test_v3_generic_long_does_not_require_steady_label(
    settings, database, wallets, stage_batch, enabled
):
    async with stage_batch() as (conn, batch):
        await conn.execute(
            "UPDATE smart_money.wallet_metrics SET labels=labels-'steady' WHERE batch_id=%s", (batch,)
        )
    scope = Scope(
        "alice",
        str(uuid4()),
        str(uuid4()),
        "similar_wallet",
        "similar_long",
        batch,
        180,
        wallet_address=wallets[0],
        limit=5,
    )
    async with repository(settings, mode="optimized" if enabled else "baseline", threshold=0) as repo:
        rows = await repo.query("similar_wallets", scope)
    assert rows and all("steady_confidence" not in r for r in rows)


@pytest.mark.parametrize("fault", ["no_vectors", "ties", "single", "foreign_version"])
async def test_v3_diversity_never_fills_missing_or_redundant_candidates(
    settings, wallets, stage_batch, fault
):
    async with stage_batch() as (conn, batch):
        if fault == "no_vectors":
            await conn.execute(
                "UPDATE smart_money.wallet_vectors SET trusted=false WHERE batch_id=%s", (batch,)
            )
        elif fault == "foreign_version":
            await conn.execute(
                "UPDATE smart_money.wallet_vectors SET feature_version='other' WHERE batch_id=%s", (batch,)
            )
        elif fault == "single":
            await conn.execute(
                "UPDATE smart_money.wallet_vectors SET trusted=false WHERE batch_id=%s AND wallet_address<>%s",
                (batch, wallets[0]),
            )
        # stage_batch already pins all vectors to one target, so ties covers all-zero pair distances.
    scope = Scope(
        "alice", str(uuid4()), str(uuid4()), "similar_wallet", "diverse_wallets", batch, 30, limit=3
    )
    async with repository(settings) as repo:
        rows = await repo.query("diverse_wallets", scope)
    assert len(rows) == (0 if fault in {"no_vectors", "foreign_version"} else 1)


@pytest.mark.parametrize("fault", ["timeout", "fabrication"])
async def test_v3_diversity_generation_failure_keeps_verified_data(settings, chat, monkeypatch, fault):
    original = MockModel.json

    async def broken(self, purpose, payload, deadline):
        if purpose == "rag_summary":
            if fault == "timeout":
                raise ModelFailure("MODEL_TIMEOUT")
            return {"summary": "这三个钱包未来一定盈利。", "claim_ids": ["foreign"]}
        return await original(self, purpose, payload, deadline)

    monkeypatch.setattr(MockModel, "json", broken)
    body = await request(settings, True, chat, q6())
    assert body["status"] == "partial" and body["analysis"] is None and body["data"]["items"]


def test_v3_diversity_guard_rejects_foreign_or_dropped_claims():
    scope = Scope("a", "s", "r", "similar_wallet", "diverse_wallets", "batch", 30)
    rows = [
        {
            "wallet_address": "a",
            "batch_id": "batch",
            "window_days": 30,
            "pnl_rank": 1,
            "rank": 1,
            "style_description": "事实",
            "evidence_id": "e",
            "comparison_text": "比较",
            "conclusion_win_pnl": "胜率和PnL事实",
            "conclusion_roi_trades": "ROI和交易次数事实",
        }
    ]
    claims = catalog_for(scope, rows)
    raw = {
        "claim_ids": [c["claim_id"] for c in claims],
        "summary": "。".join(c["text"] for c in claims) + "。",
    }
    assert validate_summary(raw, claims)["evidence_ids"] == ["e"]
    with pytest.raises(PlanRejected):
        validate_summary({**raw, "claim_ids": ["foreign", "other"]}, claims)
    with pytest.raises(PlanRejected):
        catalog_for(scope, [{**rows[0], "pnl_rank": 21}])


async def test_v3_missing_top20_vector_never_promotes_rank21(settings, database, large_snapshot):
    batch = str(uuid4())
    async with await psycopg.AsyncConnection.connect(database["admin"], row_factory=dict_row) as conn:
        await conn.execute(
            "INSERT INTO smart_money.data_batches(batch_id,source,chain,as_of,source_watermark,source_executions,metric_version,feature_version,source_hash,status) "
            "SELECT %s,source,chain,as_of,source_watermark,source_executions,metric_version,feature_version,%s,'loading' "
            "FROM smart_money.data_batches WHERE batch_id=%s",
            (batch, batch, large_snapshot),
        )
        fields = (
            "wallet_address,window_days,realized_pnl_sol,invested_capital_sol,winning_closes,losing_closes,"
            "breakeven_closes,trade_count,token_count,active_days,labels,features,data_coverage,eligible,exclusion_reasons"
        )
        await conn.execute(
            f"INSERT INTO smart_money.wallet_metrics(batch_id,{fields}) SELECT %s,{fields} "
            "FROM smart_money.wallet_metrics WHERE batch_id=%s",
            (batch, large_snapshot),
        )
        await conn.execute(
            "INSERT INTO smart_money.wallet_vectors SELECT %s,wallet_address,window_days,feature_version,behavior_vector,"
            "document_terms,document_text,trusted,created_at FROM smart_money.wallet_vectors WHERE batch_id=%s",
            (batch, large_snapshot),
        )
        pool = await (
            await conn.execute(
                "SELECT wallet_address::text address FROM smart_money.wallet_metrics WHERE batch_id=%s AND window_days=30 "
                "AND eligible AND NOT is_blocked ORDER BY realized_pnl_sol DESC,wallet_address LIMIT 21",
                (batch,),
            )
        ).fetchall()
        assert len(pool) == 21
        # Remove vectors from the entire frozen Top20; rank21 remains trusted and must NOT fill the pool.
        await conn.execute(
            "UPDATE smart_money.wallet_vectors SET trusted=false WHERE batch_id=%s AND window_days=30 "
            "AND wallet_address::text=ANY(%s)",
            (batch, [r["address"] for r in pool[:20]]),
        )
        await conn.execute(
            "UPDATE smart_money.data_batches SET status='published',published_at=now() WHERE batch_id=%s",
            (batch,),
        )
    scope = Scope(
        "alice", str(uuid4()), str(uuid4()), "similar_wallet", "diverse_wallets", batch, 30, limit=3
    )
    for mode in ("baseline", "optimized"):
        async with repository(settings, mode=mode) as repo:
            assert await repo.query("diverse_wallets", scope) == []


async def test_v3_paired_all_three_questions(settings, database, large_snapshot):
    from smart_money_agent.evaluation import Case, run_rounds

    cases = [Case.model_validate(c) for c in json.loads(Path("evaluation/rag_cases_v6.json").read_text())]
    reports = []
    for enabled in (False, True):
        app = create_app(settings.model_copy(update={"rag_optimization_enabled": enabled}))
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                headers={"x-api-key": "test-a"},
            ) as client:
                report = await run_rounds(
                    client,
                    database["role"]("eval"),
                    {
                        "model_mode": "mock",
                        "reasoner_model_id": "offline-stub-v1",
                        "rag_mode": "optimized" if enabled else "baseline",
                        "rag_optimization_enabled": enabled,
                        "assurance": "contract_smoke",
                        "policy_version": "metrics4-filter-v1",
                    },
                    "rag-v3-" + uuid4().hex,
                    rounds=1,
                    cases=cases,
                    dataset_version="rag-v6-q6-conclusion-first",
                    compare_to_group_id=reports[0]["group_run_id"] if reports else None,
                )
        assert report["batch_id"] == large_snapshot
        assert report["score_summary"]["passed_questions"] == 3, report
        reports.append(report)
    Path("reports/rag-v6-paired-evaluation.json").write_text(
        json.dumps(
            {"assurance": "synthetic_data_mock_model", "baseline": reports[0], "optimized": reports[1]},
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )
