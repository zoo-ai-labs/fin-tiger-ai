"""Q9 follows the original Q6 Top20, not the displayed representatives or latest batch."""

# ruff: noqa: F811
import json
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg
import pytest
import pytest_asyncio
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from smart_money_agent.api import create_app
from smart_money_agent.errors import Forbidden
from smart_money_agent.evaluation import Case, run_rounds
from smart_money_agent.models import BusinessRoute, ToolProposal
from smart_money_agent.questions import q6, q9_from_q6 as q9
from smart_money_agent.routing import scenario_for
from smart_money_agent.security.tool_gate import Scope, ToolGate
from test_rag_cases import stage_batch  # noqa: F401
from test_rag_v3 import large_snapshot  # noqa: F401


@pytest_asyncio.fixture
async def boundary_pool(database, stage_batch, request):
    # Deliberately controlled unpublished fault fixture, not normal ETL output.
    async with stage_batch() as (conn, batch):
        rows = await (
            await conn.execute(
                "SELECT wallet_address::text FROM smart_money.wallet_metrics WHERE batch_id=%s "
                "AND window_days=30 AND eligible AND NOT is_blocked ORDER BY wallet_address",
                (batch,),
            )
        ).fetchall()
        addresses = [r[0] for r in rows]
        assert 8 <= len(addresses) <= 20
        for i, wallet in enumerate(addresses):
            await conn.execute(
                "UPDATE smart_money.wallet_metrics SET realized_pnl_sol=%s,winning_closes=8,losing_closes=2,"
                "breakeven_closes=0,trade_count=10,token_count=least(token_count,10),active_days=least(active_days,10) "
                "WHERE batch_id=%s AND wallet_address=%s AND window_days=30",
                (1000 - i, batch, wallet),
            )
        for i, wins, losses, trades, pnl in [
            (0, 7, 3, 10, 1000),  # exactly 70%: excluded
            (2, 1, 0, 1, 998),  # one transaction: excluded despite 100%
            (3, 0, 0, 2, 997),  # undefined win rate: excluded
            (4, 2, 0, 2, 996),  # exactly two transactions: included
            (6, 8, 2, 10, 0),  # breakeven PnL: excluded
            (7, 8, 2, 10, -1),  # loss: excluded
        ]:
            await conn.execute(
                "UPDATE smart_money.wallet_metrics SET winning_closes=%s,losing_closes=%s,trade_count=%s,"
                "token_count=least(token_count,%s),active_days=least(active_days,%s),realized_pnl_sol=%s "
                "WHERE batch_id=%s AND wallet_address=%s AND window_days=30",
                (wins, losses, trades, trades, trades, pnl, batch, addresses[i]),
            )
        await conn.execute(
            "UPDATE smart_money.wallet_vectors SET trusted=false WHERE batch_id=%s AND wallet_address=%s",
            (batch, addresses[5]),
        )
        if getattr(request, "param", None) == "no_qualifiers":
            await conn.execute(
                "UPDATE smart_money.wallet_metrics SET winning_closes=7,losing_closes=3,trade_count=10 "
                "WHERE batch_id=%s AND window_days=30 AND eligible AND NOT is_blocked",
                (batch,),
            )
    async with await psycopg.AsyncConnection.connect(database["admin"], autocommit=True) as conn:
        previous = (
            await (
                await conn.execute("SELECT batch_id FROM smart_money.active_snapshot WHERE singleton")
            ).fetchone()
        )[0]
        await conn.execute("UPDATE smart_money.active_snapshot SET batch_id=%s WHERE singleton", (batch,))
    try:
        yield batch, addresses
    finally:
        async with await psycopg.AsyncConnection.connect(database["admin"], autocommit=True) as conn:
            await conn.execute(
                "UPDATE smart_money.active_snapshot SET batch_id=%s WHERE singleton", (previous,)
            )


@pytest.mark.parametrize(
    "text",
    [q9(), q9().replace("Q6", "q6"), "在这20个钱包中筛选观察清单", "在Q6原候选中筛选胜率高于70%的钱包，生成观察清单"],
)
def test_q9_source_route(text):
    assert scenario_for(text) == "diverse_watchlist"
    assert BusinessRoute(intent="rank_query", scenario="diverse_watchlist", window_days=30, limit=10)


@pytest.mark.parametrize("enabled", [False, True])
async def test_q9_filters_entire_pool_and_boundaries(settings, boundary_pool, chat, enabled, database):
    batch, wallets = boundary_pool
    app = create_app(settings.model_copy(update={"rag_optimization_enabled": enabled}))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test", headers={"x-api-key": "test-a"}
        ) as client:
            session = uuid4()
            source = (await chat(client, q6(), session)).json()
            assert source["code"] == "OK", source
            body = (await chat(client, q9(), session)).json()
    assert body["code"] == "OK", body
    assert body["scenario"] == "diverse_watchlist" and body["data"]["kind"] == "wallet_watchlist"
    assert body["meta"]["batch_id"] == batch and body["meta"]["window_days"] == 30
    assert body["meta"]["source_request_id"] == source["request_id"]
    assert body["meta"]["candidate_pool_count"] == len(wallets)
    got = [i["wallet_address"] for i in body["data"]["items"]]
    assert wallets[4] in got and wallets[5] in got  # two trades and missing vector still valid
    assert not set([wallets[i] for i in (0, 2, 3, 6, 7)]) & set(got)
    assert set(got) - {i["wallet_address"] for i in source["data"]["items"]}
    assert body["analysis"] is None and body["meta"]["rag_mode"] is None
    assert all("WIN_RATE_GT_70_PERCENT" in i["reasons"] for i in body["data"]["items"])
    async with await psycopg.AsyncConnection.connect(database["admin"], row_factory=dict_row) as conn:
        row = await (
            await conn.execute(
                "SELECT context_summary FROM smart_money.conversation_logs WHERE request_id=%s",
                (source["request_id"],),
            )
        ).fetchone()
        assert set(row["context_summary"]["pool_wallets"]) == set(wallets)


async def test_q9_no_source_or_other_session_never_searches_globally(client, chat, boundary_pool):
    assert (await chat(client, q9())).json()["code"] == "NEEDS_CLARIFICATION"
    session = uuid4()
    assert (await chat(client, q6(), session)).json()["code"] == "OK"
    assert (await chat(client, q9(), uuid4())).json()["code"] == "NEEDS_CLARIFICATION"
    response = await chat(client, q9(), session, key="test-b")
    assert response.status_code == 403


async def test_q9_keeps_old_snapshot_and_survives_intervening_turns(client, chat, boundary_pool, database):
    batch, _ = boundary_pool
    session = uuid4()
    source = (await chat(client, q6(), session)).json()
    await chat(client, "解释一下PnL的含义", session)
    await chat(client, "解释一下ROI的含义", session)
    async with await psycopg.AsyncConnection.connect(database["admin"], autocommit=True) as conn:
        await conn.execute(
            "UPDATE smart_money.active_snapshot SET batch_id=%s WHERE singleton", (database["batch"],)
        )
    result = (await chat(client, q9().replace("最近30天", ""), session)).json()
    assert result["code"] == "OK", result
    assert result["meta"]["batch_id"] == batch and result["meta"]["source_request_id"] == source["request_id"]
    assert result["meta"]["window_days"] == 30


@pytest.mark.parametrize("fault", ["pool", "policy", "count", "window", "revoked"])
async def test_q9_rejects_corrupt_or_revoked_source(client, chat, boundary_pool, database, fault):
    batch, _ = boundary_pool
    session = uuid4()
    source = (await chat(client, q6(), session)).json()
    async with await psycopg.AsyncConnection.connect(
        database["admin"], autocommit=True, row_factory=dict_row
    ) as conn:
        row = await (
            await conn.execute(
                "SELECT context_summary,response_payload FROM smart_money.conversation_logs "
                "WHERE request_id=%s",
                (source["request_id"],),
            )
        ).fetchone()
        summary, payload = row["context_summary"], row["response_payload"]
        if fault == "pool":
            summary["pool_wallets"] = summary["pool_wallets"][1:]
            payload["meta"]["candidate_pool_count"] = len(summary["pool_wallets"])
        elif fault == "policy":
            summary.pop("pool_policy")
        elif fault == "count":
            payload["meta"]["candidate_pool_count"] = 0
        elif fault == "window":
            payload["meta"]["window_days"] = 180
        else:
            await conn.execute("UPDATE smart_money.data_batches SET revoked=true WHERE batch_id=%s", (batch,))
        await conn.execute(
            "UPDATE smart_money.conversation_logs SET context_summary=%s,response_payload=%s "
            "WHERE request_id=%s",
            (Jsonb(summary), Jsonb(payload), source["request_id"]),
        )
    body = (await chat(client, q9(), session)).json()
    assert body["code"] == (
        "NEEDS_CLARIFICATION"
        if fault == "policy"
        else "DATA_NOT_READY"
        if fault == "revoked"
        else "FORBIDDEN"
    ), body


@pytest.mark.parametrize(
    "change",
    [{"window_days": 180}, {"limit": 20}, {"min_win_rate": "0.60"}, {"min_trades": 30}, {"min_pnl": "-1"}],
)
async def test_q9_rejects_conflicting_parameters(client, chat, change):
    assert (await chat(client, q9(), parameters=change)).json()["code"] == "NEEDS_CLARIFICATION"


@pytest.mark.parametrize(
    "old,new",
    [("高于70%", "不低于70%"), ("高于70%", "高于60%"), ("不少于2次", "超过2次"), ("大于0", "大于-1")],
)
async def test_q9_rejects_conflicting_literal_thresholds(client, chat, old, new):
    body = (await chat(client, q9().replace(old, new))).json()
    assert body["code"] == "NEEDS_CLARIFICATION", body


async def test_q9_no_vector_lookup_or_generation_and_request_replay(client, chat, boundary_pool, monkeypatch):
    session = uuid4()
    source = (await chat(client, q6(), session)).json()
    repo = client.app.state.service.repository
    original = repo.select

    async def checked(sql, params):
        assert "wallet_vectors" not in sql
        return await original(sql, params)

    monkeypatch.setattr(repo, "select", checked)
    model = client.app.state.model
    model_json = model.json

    async def decision_only(purpose, payload, deadline):
        assert purpose in {"route", "plan"}
        return await model_json(purpose, payload, deadline)

    monkeypatch.setattr(model, "json", decision_only)
    request_id = uuid4()
    body = (await chat(client, q9(), session, request_id=request_id)).json()
    repeated = (await chat(client, q9(), session, request_id=request_id)).json()
    assert body["code"] == "OK" and body == repeated
    assert body["analysis"] is None and body["meta"]["source_request_id"] == source["request_id"]


async def test_q9_no_representatives_still_uses_financial_pool(client, chat, boundary_pool, database):
    batch, _ = boundary_pool
    # Simulate empty representative retrieval without mutating published vectors.
    from unittest.mock import AsyncMock

    repo = client.app.state.service.repository
    original = repo.query

    async def no_representatives(tool, scope):
        return [] if tool == "diverse_wallets" else await original(tool, scope)

    repo.query = AsyncMock(side_effect=no_representatives)
    session = uuid4()
    source = (await chat(client, q6(), session)).json()
    assert source["code"] == "NO_DATA" and source["meta"]["candidate_pool_count"] > 0
    body = (await chat(client, q9(), session)).json()
    assert body["code"] == "OK" and body["meta"]["batch_id"] == batch


def test_q9_tool_gate_requires_original_source_scope():
    valid = Scope(
        "a",
        "s",
        "r",
        "rank_query",
        "diverse_watchlist",
        "batch",
        30,
        limit=10,
        candidate_ids=("wallet",),
        candidate_set_ref="source",
        filters={"min_pnl": "0", "min_win_rate": "0.70", "min_trades": 2},
    )
    proposal = ToolProposal(action="call", tool_id="watchlist_from_diverse", args=ToolGate.public_args(valid))
    assert ToolGate().authorize(proposal, valid) == "watchlist_from_diverse"
    from dataclasses import replace

    with pytest.raises(Forbidden):
        ToolGate().authorize(proposal, replace(valid, candidate_set_ref=None))


async def test_q6_q9_paired_original_top20_evaluation(settings, database, large_snapshot, chat):
    cases = [Case.model_validate(c) for c in json.loads(Path("evaluation/q6_q9_cases_v1.json").read_text())]
    reports = []
    result_sets = []
    for enabled in (False, True):
        app = create_app(settings.model_copy(update={"rag_optimization_enabled": enabled}))
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                headers={"x-api-key": "test-a"},
            ) as c:
                report = await run_rounds(
                    c,
                    database["role"]("eval"),
                    {
                        "model_mode": "mock",
                        "reasoner_model_id": "offline-stub-v1",
                        "rag_mode": "optimized" if enabled else "baseline",
                        "rag_optimization_enabled": enabled,
                        "assurance": "contract_smoke",
                        "policy_version": "q9-source-v1",
                    },
                    "q6-q9-" + uuid4().hex,
                    rounds=1,
                    cases=cases,
                    dataset_version="q6-q9-source-v1",
                    compare_to_group_id=reports[0]["group_run_id"] if reports else None,
                )
        assert report["score_summary"]["passed_questions"] == 2, report
        reports.append(report)
        q9_answer = report["rounds"][0]["question_scores"][-1]["answer"]
        result_sets.append([i["wallet_address"] for i in q9_answer["data"]["items"]])
        assert q9_answer["meta"]["candidate_pool_count"] == 20
    assert result_sets[0] == result_sets[1]  # Q6 MMR changes representatives, not the Top20 pool.
    Path("reports/q6-q9-source-evaluation.json").write_text(
        json.dumps(
            {"assurance": "synthetic_data_mock_model", "baseline": reports[0], "optimized": reports[1]},
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )


@pytest.mark.parametrize("boundary_pool", ["no_qualifiers"], indirect=True)
async def test_q9_no_matches_returns_empty_instead_of_global_fallback(client, chat, boundary_pool):
    session = uuid4()
    source = (await chat(client, q6(), session)).json()
    body = (await chat(client, q9(), session)).json()
    assert body["code"] == "NO_DATA" and body["data"]["items"] == []
    assert body["meta"]["source_request_id"] == source["request_id"]
    assert body["meta"]["candidate_pool_count"] == source["meta"]["candidate_pool_count"]


@pytest.mark.parametrize("other_owner,other_session", [(True, False), (False, True)])
async def test_q9_source_reader_checks_owner_and_session(
    client, chat, boundary_pool, other_owner, other_session
):
    session = uuid4()
    source = (await chat(client, q6(), session)).json()
    async with client.app.state.db.session.connection() as conn:
        with pytest.raises(Forbidden):
            await client.app.state.service.sessions.diversity_source(
                conn,
                "bob" if other_owner else "alice",
                uuid4() if other_session else session,
                source["request_id"],
            )


async def test_q9_recovery_keeps_recorded_source_instead_of_newer_q6(client, chat, boundary_pool):
    import time
    from smart_money_agent.models import ChatRequest

    session = uuid4()
    old = (await chat(client, q6(), session)).json()
    newer = (await chat(client, q6(), session)).json()
    service = client.app.state.service
    async with client.app.state.db.session.connection() as conn:
        recent = await service.sessions.recent(conn, session)
        assert str(recent[0]["request_id"]) == newer["request_id"]
        scope = await service.router.resolve(
            ChatRequest(request_id=uuid4(), session_id=session, message=q9()),
            "alice",
            conn,
            recent,
            time.monotonic() + 5,
            recovered_batch=old["meta"]["batch_id"],
            recovered_context={"source_request_id": old["request_id"]},
        )
    assert scope.candidate_set_ref == old["request_id"]
    assert len(scope.candidate_ids) == old["meta"]["candidate_pool_count"]


async def test_q9_can_follow_q6_after_rag_mode_switch(settings, chat, boundary_pool):
    session = uuid4()
    outputs = []
    for enabled, question in [(False, q6()), (True, q9())]:
        app = create_app(settings.model_copy(update={"rag_optimization_enabled": enabled}))
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                headers={"x-api-key": "test-a"},
            ) as c:
                outputs.append((await chat(c, question, session)).json())
    assert outputs[1]["code"] == "OK"
    assert outputs[1]["meta"]["source_request_id"] == outputs[0]["request_id"]
