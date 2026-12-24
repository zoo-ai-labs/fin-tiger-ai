"""Literal TOP counts bind the query; UI projection does not remove Q9 evidence fields."""

import time
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from smart_money_agent.errors import AgentError
from smart_money_agent.models import ChatRequest
from smart_money_agent.routing import Router, scenario_for
from smart_money_agent.llm.providers import MockModel
from test_question_routing import FakeRepository


@pytest.mark.parametrize(
    "question,window,count",
    [
        ("最近30天Solana已实现盈亏TOP5钱包地址？", 30, 5),
        ("最近180天Solana已实现盈亏TOP5钱包地址？", 180, 5),
        ("最近30天Solana已实现盈亏top 3钱包地址？", 30, 3),
        ("最近30天已实现盈亏前5个钱包地址是什么？", 30, 5),
    ],
)
async def test_top_literal_binds_scenario_window_and_count(question, window, count):
    router = Router(SimpleNamespace(json_retries=2), MockModel(), FakeRepository(), None)
    request = ChatRequest(request_id=uuid4(), session_id=uuid4(), message=question)
    assert scenario_for(question) == "top_wallets"
    scope = await router.resolve(request, "alice", None, [], time.monotonic() + 1)
    assert (scope.scenario, scope.window_days, scope.limit) == ("top_wallets", window, count)


@pytest.mark.parametrize("fault", ["explicit_limit", "model_limit", "conflicting_text"])
async def test_top_literal_cannot_be_silently_overridden(fault):
    class WrongCount(MockModel):
        async def json(self, *args):
            return {"intent": "rank_query", "scenario": "top_wallets", "window_days": 30, "limit": 10}

    repo = FakeRepository()
    router = Router(
        SimpleNamespace(json_retries=2), WrongCount() if fault == "model_limit" else MockModel(), repo, None
    )
    request = ChatRequest(
        request_id=uuid4(),
        session_id=uuid4(),
        message="最近30天Solana已实现盈亏TOP5钱包地址？" + ("给我3个" if fault == "conflicting_text" else ""),
        parameters={"limit": 10} if fault == "explicit_limit" else {},
    )
    with pytest.raises(AgentError) as error:
        await router.resolve(request, "alice", None, [], time.monotonic() + 1)
    assert error.value.code == "NEEDS_CLARIFICATION" and not repo.requested


@pytest.mark.parametrize("window", [30, 180])
async def test_top_literal_runs_actual_api_and_preserves_shared_audit_fields(client, chat, window):
    result = (await chat(client, f"最近{window}天Solana已实现盈亏TOP5钱包地址？")).json()
    assert result["code"] == "OK", result
    assert result["scenario"] == "top_wallets" and result["data"]["kind"] == "wallet_rank"
    assert result["meta"]["window_days"] == window and result["analysis"] is None
    rows = result["data"]["items"]
    assert len(rows) == 5 and [r["rank"] for r in rows] == [1, 2, 3, 4, 5]
    assert [Decimal(r["pnl_sol"]) for r in rows] == sorted(
        (Decimal(r["pnl_sol"]) for r in rows), reverse=True
    )
    assert all(
        {"rank", "wallet_address", "pnl_sol", "roi", "win_rate", "trade_count"} <= r.keys() for r in rows
    )
