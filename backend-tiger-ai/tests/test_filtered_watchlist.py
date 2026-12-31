"""Independent Q9: global snapshot/30D SQL, no Q6 pool or extra displayed metrics."""

# ruff: noqa: F811
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
import time
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import psycopg
import pytest
from psycopg.rows import dict_row

from smart_money_agent.api import create_app
from smart_money_agent.errors import AgentError, Forbidden
from smart_money_agent.evaluation import Case, Expected, Turn, run_cases
from smart_money_agent.llm.providers import LiveModel, MockModel
from smart_money_agent.models import ChatRequest, ToolProposal, validate_address
from smart_money_agent.questions import q12, q9_from_q6
from smart_money_agent.routing import Router, scenario_for
from smart_money_agent.security.tool_gate import Scope, ToolGate
from test_question_routing import FakeRepository
from test_rag_cases import stage_batch  # noqa: F401
from test_jev_integration import JevEndpoint, jev_settings


WATCHLIST_ZH = q12(locale="zh")


def address(index):
    number = int.from_bytes(bytes([47]) * 31 + bytes([index]), "big")
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    result = ""
    while number:
        number, digit = divmod(number, 58)
        result = alphabet[digit] + result
    return validate_address(result)


@pytest.fixture
async def global_batch(database, stage_batch, request):
    addresses = [address(i) for i in range(35)]
    async with stage_batch() as (conn, batch):
        for i, wallet in enumerate(addresses):
            wins, losses, trades, pnl, capital, eligible, labels = 9, 1, 10, 1000 - i, 100, True, '{}'
            if i < 20:
                wins, losses, pnl = 7, 3, 2000 - i  # all Top20 fail the strict >70% policy
            if i in (20, 21):
                pnl = 1000  # stable address tie break
            if i == 24:
                wins, losses, trades = 2, 0, 2
            if i == 26:
                pnl = 0
            if i == 27:
                pnl = -1
            if i == 28:
                wins, losses, trades = 0, 0, 2
            if i == 29:
                wins, losses, trades = 1, 0, 1
            if i == 30:
                capital = 0  # NULL ROI is displayed, not an extra admission filter
            if i == 32:
                eligible = False
            if i == 33:
                eligible, labels = False, '{"blocked":true}'
            await conn.execute(
                "INSERT INTO smart_money.wallet_metrics(batch_id,wallet_address,window_days,realized_pnl_sol,"
                "invested_capital_sol,winning_closes,losing_closes,breakeven_closes,trade_count,token_count,"
                "active_days,labels,features,data_coverage,eligible) "
                "VALUES(%s,%s,30,%s,%s,%s,%s,0,%s,0,0,%s::jsonb,'{}'::jsonb,1,%s)",
                (batch, wallet, pnl, capital, wins, losses, trades, labels, eligible),
            )
        if getattr(request, "param", None) == "empty":
            await conn.execute(
                "UPDATE smart_money.wallet_metrics SET winning_closes=7,losing_closes=3,breakeven_closes=0,trade_count=10,"
                "token_count=least(token_count,10),active_days=least(active_days,10) "
                "WHERE batch_id=%s AND window_days=30", (batch,),
            )
    async with await psycopg.AsyncConnection.connect(database["admin"], autocommit=True) as conn:
        previous = (await (await conn.execute("SELECT batch_id FROM smart_money.active_snapshot")).fetchone())[0]
        await conn.execute("UPDATE smart_money.active_snapshot SET batch_id=%s", (batch,))
    try:
        yield batch, addresses
    finally:
        async with await psycopg.AsyncConnection.connect(database["admin"], autocommit=True) as conn:
            await conn.execute("UPDATE smart_money.active_snapshot SET batch_id=%s", (previous,))


@pytest.mark.parametrize("text", [WATCHLIST_ZH, WATCHLIST_ZH.replace("最近30天", "最近 30 天").replace("高于70%", "高于 70%"), "筛选胜率高于70%的钱包，生成观察清单"])
async def test_current_q9_scope_is_independent_and_does_not_inherit_context(text):
    repo, sessions = FakeRepository(), SimpleNamespace(diversity_source=AsyncMock(side_effect=AssertionError("Q6 read")))
    router = Router(SimpleNamespace(json_retries=2), MockModel(), repo, sessions)
    request = ChatRequest(request_id=uuid4(), session_id=uuid4(), message=text)
    scope = await router.resolve(request, "alice", None, [{"request_id": uuid4(), "context_summary": {
        "scenario": "diverse_wallets", "window_days": 180, "source_request_id": str(uuid4()),
    }}], time.monotonic() + 1)
    assert scenario_for(text) == scope.scenario == "filtered_watchlist"
    assert scope.window_days == 30 and scope.limit == 10
    assert scope.candidate_ids == () and scope.candidate_set_ref is None
    assert repo.requested == [None]
    sessions.diversity_source.assert_not_called()
    assert scenario_for(q9_from_q6()) == "diverse_watchlist"


@pytest.mark.parametrize("message,parameters", [
    (WATCHLIST_ZH.replace("30天", "180天"), {}), (WATCHLIST_ZH, {"window_days": 180}),
    (WATCHLIST_ZH.replace("10个", "11个"), {}), (WATCHLIST_ZH, {"limit": 11}),
    (WATCHLIST_ZH.replace("高于70%", "不低于70%"), {}),
    (WATCHLIST_ZH.replace("高于70%", "低于70%"), {}), (WATCHLIST_ZH.replace("高于70%", "高于80%"), {}),
    (WATCHLIST_ZH.replace("不少于2次", "大于2次"), {}), (WATCHLIST_ZH.replace("不少于2次", "不少于3次"), {}),
    (WATCHLIST_ZH.replace("盈亏大于0", "盈亏大于100"), {}), (WATCHLIST_ZH.replace("盈亏大于0", "盈亏>=0"), {}),
    (WATCHLIST_ZH, {"min_win_rate": "0.8"}), (WATCHLIST_ZH, {"wallet_address": address(1)}),
])
async def test_q9_conflicting_fixed_policy_is_rejected_before_query(message, parameters):
    repo = FakeRepository()
    router = Router(SimpleNamespace(json_retries=2), MockModel(), repo, None)
    req = ChatRequest(request_id=uuid4(), session_id=uuid4(), message=message, parameters=parameters)
    with pytest.raises(AgentError) as exc:
        await router.resolve(req, "alice", None, [], time.monotonic() + 1)
    assert exc.value.code == "NEEDS_CLARIFICATION" and not repo.requested


@pytest.mark.parametrize("enabled", [False, True])
async def test_q9_searches_beyond_top20_and_needs_no_vectors_or_q6(settings, global_batch, chat, database, enabled):
    batch, addresses = global_batch
    endpoint = JevEndpoint()
    config = jev_settings(settings).model_copy(update={"rag_optimization_enabled": enabled})
    model = LiveModel(config, httpx.AsyncClient(transport=httpx.MockTransport(endpoint)))
    app = create_app(config, model)
    async with app.router.lifespan_context(app):
        service = app.state.service
        service.sessions.diversity_source = AsyncMock(side_effect=AssertionError("Q6 source must not be read"))
        service.repository.diversity_pool = AsyncMock(side_effect=AssertionError("Q6 pool must not be read"))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers={"x-api-key": "test-a"}) as client:
            sid, rid = uuid4(), uuid4()
            result = (await chat(client, WATCHLIST_ZH, sid, rid)).json()
            assert result["code"] == "OK", result
            assert (await chat(client, WATCHLIST_ZH, sid, rid)).json() == result
            smaller = (await chat(client, WATCHLIST_ZH.replace("10个", "3个"))).json()
    async with await psycopg.AsyncConnection.connect(database["admin"], row_factory=dict_row) as conn:
        truth = await (await conn.execute(
            "SELECT wallet_address::text AS address FROM smart_money.wallet_metrics WHERE batch_id=%s "
            "AND window_days=30 AND eligible AND NOT is_blocked AND realized_pnl_sol>0 AND win_rate>0.70 "
            "AND trade_count>=2 ORDER BY realized_pnl_sol DESC,wallet_address LIMIT 10", (batch,),
        )).fetchall()
    items = result["data"]["items"]
    assert [i["wallet_address"] for i in items] == [r["address"] for r in truth]
    assert len(items) == 10 and [i["rank"] for i in items] == list(range(1, 11))
    assert addresses[24] in {i["wallet_address"] for i in items}
    assert next(i for i in items if i["wallet_address"] == addresses[30])["roi"] is None
    assert not set(addresses[:20]) & {i["wallet_address"] for i in items}
    assert [i["wallet_address"] for i in smaller["data"]["items"]] == [i["wallet_address"] for i in items[:3]]
    assert result["analysis"] is None and result["meta"]["rag_mode"] is None
    assert result["meta"]["source_request_id"] is result["meta"]["candidate_pool_count"] is None
    assert result["meta"]["batch_id"] == batch and result["meta"]["window_days"] == 30
    assert all(Decimal(i["win_rate"]) > Decimal('.70') and i["trade_count"] >= 2 for i in items)
    core = {"rank", "wallet_address", "explorer_url", "pnl_sol", "roi", "win_rate", "trade_count", "evidence_id", "reasons", "risk_codes"}
    assert all(set(i) == core for i in items)
    assert all(purpose in {"route", "plan"} for purpose, _, _ in endpoint.calls)


@pytest.mark.parametrize("global_batch", ["empty"], indirect=True)
async def test_no_matches_and_independent_evaluation(client, chat, global_batch, database):
    result = (await chat(client, WATCHLIST_ZH)).json()
    assert result["code"] == "NO_DATA" and result["data"]["items"] == []
    assert "Q6" not in result["message"]
    case = Case(case_id="CURRENT_Q9_EMPTY", scenario="filtered_watchlist", turns=[Turn(message=WATCHLIST_ZH, expected=Expected(
        code="NO_DATA", scenario="filtered_watchlist", window_days=30, target_window=30,
        sql_oracle="filtered_watchlist", limit=10,
    ))])
    report = await run_cases(client, database["role"]("eval"), [case], {
        "model_mode": "mock", "reasoner_model_id": "offline-stub-v1", "assurance": "contract_smoke", "policy_version": "p0-v1",
    }, "independent-q9-"+uuid4().hex)
    assert report["summaries"][0]["passed_count"] == 1


@pytest.mark.parametrize("change", [{"candidate_ids": (address(1),)}, {"candidate_set_ref": "old-q6"}, {"window_days": 180}, {"limit": 20}, {"filters": {}}])
def test_tool_gate_cannot_turn_global_q9_into_other_scope(change):
    scope = Scope("alice", str(uuid4()), str(uuid4()), "rank_query", "filtered_watchlist", str(uuid4()), 30,
                  limit=10, filters={"min_pnl": "0", "min_win_rate": "0.70", "min_trades": 2})
    hacked = replace(scope, **change)
    proposal = ToolProposal(action="call", tool_id="filtered_watchlist", args=ToolGate.public_args(hacked))
    with pytest.raises(Forbidden):
        ToolGate().authorize(proposal, hacked)
