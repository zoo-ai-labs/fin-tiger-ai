"""Bilingual scope parity, using local model doubles and no database."""

import json
from importlib.resources import files
from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from smart_money_agent.errors import AgentError
from smart_money_agent.llm.providers import LiveModel
from smart_money_agent.metric_definitions import definition_data, is_definition_question
from smart_money_agent.models import ChatRequest
from smart_money_agent.questions import SHORT_WALLET, STEADY_WALLET
from smart_money_agent.routing import Router
from test_jev_integration import JevEndpoint
from test_jev_protocol import config
from test_question_routing import FakeRepository, RecordingRouterModel

QUESTIONS = json.loads(files("smart_money_agent").joinpath("fixtures/questions.json").read_text())


def make_request(text, **parameters):
    return ChatRequest(message=text, parameters=parameters, request_id=uuid4(), session_id=uuid4())


def make_router(model=None):
    repo = FakeRepository()
    repo.diversity_pool = AsyncMock(return_value=(SHORT_WALLET, STEADY_WALLET))
    return Router(SimpleNamespace(json_retries=0), model or RecordingRouterModel(), repo, None)


@pytest.mark.parametrize("qid", [f"Q{number}" for number in range(1, 14)])
async def test_standard_questions_bind_identical_scopes(qid):
    router = make_router()
    zh, en = QUESTIONS[qid]["zh"], QUESTIONS[qid]["en"]
    request = make_request(zh)
    expected = await router.resolve(request, "alice", None, [], monotonic() + 2)
    actual = await router.resolve(request.model_copy(update={"message": en}), "alice", None, [], monotonic() + 2)
    assert actual == expected
    assert [p["question"] for p in router.model.calls] == [zh, en]
    if qid in {"Q7", "Q13"}:
        assert not router.repository.requested


@pytest.mark.parametrize("question,scenario,window,count", [
    ("Rank the 4 most profitable Solana wallets in the last 180 days.", "top_wallets", 180, 4),
    ("Which 6 wallets have the highest win rate over the past month?", "top_win_rate", 30, 6),
    (f"Find 2 wallets similar to wallet {SHORT_WALLET} for a 180-day period.", "similar_long", 180, 2),
    (f"Show 4 similar wallets for {SHORT_WALLET} for the last 30 days.", "similar_short", 30, 4),
    (f"Find 2 nearest wallets per metric for {SHORT_WALLET}: PnL, ROI, win rate and trade count. "
     "Deduplicate and show up to 8 wallets.", "similar_per_metric", 30, 8),
    (f"Summarize wallet {STEADY_WALLET} in three sentences for the last six months.", "wallet_profile", 180, 1),
    ("Filter 4 wallets by PnL > 0, win rate > 70%, and trade count >= 2.", "filtered_watchlist", 30, 4),
    ("What does ROI mean?", "metric_definitions", None, 1),
])
async def test_free_text_native_protocol_keeps_literal_slots(question, scenario, window, count):
    endpoint = JevEndpoint()
    model = LiveModel(config(router_model_id="jev-deployment"), httpx.AsyncClient(transport=httpx.MockTransport(endpoint)))
    try:
        router = make_router(model)
        scope = await router.resolve(make_request(question), "alice", None, [], monotonic() + 2)
    finally:
        await model.close()
    assert (scope.scenario, scope.window_days, scope.limit) == (scenario, window, count)
    assert endpoint.calls[0][1]["state"]["question"] == question


@pytest.mark.parametrize("qid,old,new", [
    ("Q1", "30 days", "45 days"),
    ("Q6", "top 20", "top 30"),
    ("Q9", "12 wallets", "8 wallets"),
    ("Q9", "3 closest", "4 closest"),
    ("Q12", "above 0", "at least 0"),
    ("Q12", "above 70%", "at least 70%"),
    ("Q12", "above 70%", "above 75%"),
    ("Q12", "at least 2 trades", "more than 2 trades"),
    ("Q12", "at least 2 trades", "at least 3 trades"),
    ("Q12", "up to 10 wallets", "up to 12 wallets"),
])
async def test_conflicting_english_slots_fail_before_snapshot(qid, old, new):
    router = make_router()
    assert old in QUESTIONS[qid]["en"]
    request = make_request(QUESTIONS[qid]["en"].replace(old, new))
    with pytest.raises(AgentError) as error:
        await router.resolve(request, "alice", None, [], monotonic() + 2)
    assert error.value.code == "NEEDS_CLARIFICATION"
    assert not router.repository.requested


@pytest.mark.parametrize("parameters,route", [
    ({"limit": 3}, {"scenario": "similar_short", "intent": "similar_wallet"}),
    ({"window_days": 180}, {"scenario": "similar_short", "intent": "similar_wallet"}),
    ({}, {"scenario": "similar_short", "intent": "similar_wallet", "limit": 3}),
    ({}, {"scenario": "wallet_profile", "intent": "wallet_evaluate"}),
])
async def test_english_query_cannot_be_reinterpreted_by_explicit_params_or_model(parameters, route):
    router = make_router(SimpleNamespace(json=AsyncMock(return_value=route)))
    request = make_request(QUESTIONS["Q4"]["en"], **parameters)
    with pytest.raises(AgentError) as error:
        await router.resolve(request, "alice", None, [], monotonic() + 2)
    assert error.value.code == "NEEDS_CLARIFICATION"
    assert not router.repository.requested


def test_definitions_preserve_metric_order_and_exclude_market_queries():
    text = "Please explain trade count, return on investment, win rate and P&L."
    assert is_definition_question(text)
    assert [item["code"] for item in definition_data(text)["items"]] == ["trade_count", "roi", "win_rate", "pnl"]
    assert not is_definition_question("What is the win rate of this wallet?")
    assert not is_definition_question(QUESTIONS["Q1"]["en"])
    assert not is_definition_question(QUESTIONS["Q3"]["en"])
