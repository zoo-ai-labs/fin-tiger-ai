"""Win-rate ranking: typed Jev routing, authorized SQL, edge cases and API persistence."""

import time
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import httpx
import psycopg
from psycopg.rows import dict_row
import pytest
import pytest_asyncio

from smart_money_agent.errors import AgentError, Forbidden
from smart_money_agent.llm import jev
from smart_money_agent.llm.providers import LiveModel, MockModel
from smart_money_agent.models import ChatRequest, ToolProposal
from smart_money_agent.questions import q3
from smart_money_agent.routing import Router, scenario_for
from smart_money_agent.security.tool_gate import Scope, ToolGate
from test_question_routing import FakeRepository
from test_jev_integration import JevEndpoint, jev_settings
import test_jev_live as live_support
from test_jev_protocol import answer

QUESTION = q3()


def test_native_jev_selected_win_rate_scenario_preserves_explicit_limit():
    payload = {"question": QUESTION, "parameters": {}, "recent": []}
    body = jev.request_body("test-only", "route", payload)
    response = answer(body, {"scenario": "top_win_rate", "window": "30", "limit": "5"})
    assert jev.decode_response(response, body, "route", payload) == {
        "intent": "rank_query", "scenario": "top_win_rate", "window_days": 30, "limit": 5
    }


@pytest.mark.parametrize("question,count", [
    (QUESTION, 5),
    ("最近30天Solana胜率top 3钱包地址？", 3),
    ("最近30天胜率最高的5个Solana钱包地址？", 5),
    ("最近30天Solana胜率排名前5个钱包地址？", 5),
])
async def test_win_rate_route_binds_literal_count(question, count):
    router = Router(SimpleNamespace(json_retries=2), MockModel(), FakeRepository(), None)
    request = ChatRequest(request_id=uuid4(), session_id=uuid4(), message=question)
    assert scenario_for(question) == "top_win_rate"
    scope = await router.resolve(request, "alice", None, [], time.monotonic() + 2)
    assert (scope.intent, scope.scenario, scope.window_days, scope.limit) == (
        "rank_query", "top_win_rate", 30, count
    )
    assert not scope.filters  # no silent PnL/minimum-trades restriction


@pytest.mark.parametrize("wrong", ["scenario", "count", "parameter", "text_count"])
async def test_conflicting_ranking_requests_are_not_silently_changed(wrong):
    class WrongModel(MockModel):
        async def json(self, *args):
            return {"intent": "rank_query", "scenario": "top_wallets" if wrong == "scenario" else "top_win_rate",
                    "window_days": 30, "limit": 10 if wrong == "count" else 5}

    repo = FakeRepository()
    router = Router(SimpleNamespace(json_retries=2), WrongModel(), repo, None)
    req = ChatRequest(request_id=uuid4(), session_id=uuid4(),
                      message=QUESTION + ("给我3个" if wrong == "text_count" else ""),
                      parameters={"limit": 10} if wrong == "parameter" else {})
    with pytest.raises(AgentError) as error:
        await router.resolve(req, "alice", None, [], time.monotonic() + 2)
    assert error.value.code == "NEEDS_CLARIFICATION" and not repo.requested


def test_win_rate_tool_cannot_be_replaced_with_profit_tool_or_arbitrary_arguments():
    gate = ToolGate()
    scope = Scope("alice", str(uuid4()), str(uuid4()), "rank_query", "top_win_rate", str(uuid4()), 30)
    args = gate.public_args(scope)
    assert gate.authorize(ToolProposal(action="call", tool_id="rank_wallets_by_win_rate", args=args), scope) == "rank_wallets_by_win_rate"
    for tool, proposed in [("rank_wallets", args), ("rank_wallets_by_win_rate", {**args, "order_by": "pnl"})]:
        with pytest.raises(Forbidden):
            gate.authorize(ToolProposal(action="call", tool_id=tool, args=proposed), scope)


@pytest_asyncio.fixture
async def win_rate_batch(database, wallets):
    """Freeze controlled edge cases in a new isolated-test batch; restore active pointer."""
    batch = str(uuid4())
    async with await psycopg.AsyncConnection.connect(database["admin"], autocommit=True) as conn:
        async with conn.transaction():
            original = (await (await conn.execute("SELECT batch_id FROM smart_money.active_snapshot")).fetchone())[0]
            await conn.execute(
                "INSERT INTO smart_money.data_batches "
                "(batch_id,source,chain,as_of,source_watermark,source_executions,metric_version,feature_version,source_hash,status) "
                "SELECT %s,source,chain,as_of,source_watermark,source_executions,metric_version,feature_version,%s,'loading' "
                "FROM smart_money.data_batches WHERE batch_id=%s", (batch, "win-rate-test-" + batch, original))
            columns = ("wallet_address,window_days,realized_pnl_sol,invested_capital_sol,winning_closes,losing_closes,"
                       "breakeven_closes,trade_count,token_count,active_days,labels,features,data_coverage,eligible,exclusion_reasons")
            await conn.execute(f"INSERT INTO smart_money.wallet_metrics(batch_id,{columns}) "
                               f"SELECT %s,{columns} FROM smart_money.wallet_metrics WHERE batch_id=%s", (batch, original))
            await conn.execute("UPDATE smart_money.wallet_metrics SET eligible=false WHERE batch_id=%s", (batch,))
            # 100% with one close; three 90% cases testing sample-size and address ties;
            # rounded 2/3; NULL with breakeven-only closes; and ineligible 99%.
            cases = [(1, 0, -2, True), (9, 1, 100, True), (18, 2, -10, True),
                     (18, 2, 999, True), (2, 1, 1000, True), (0, 0, 0, True), (99, 1, 9000, False),
                     (99, 1, 9000, True), (0, 10, -100, True)]
            for address, (wins, losses, pnl, eligible) in zip(wallets, cases):
                await conn.execute(
                    "UPDATE smart_money.wallet_metrics SET winning_closes=%s,losing_closes=%s,breakeven_closes=1,"
                    "trade_count=1000,realized_pnl_sol=%s,labels=labels-'blocked',eligible=%s "
                    "WHERE batch_id=%s AND wallet_address=%s AND window_days=30",
                    (wins, losses, pnl, eligible, batch, address))
            await conn.execute(
                "UPDATE smart_money.wallet_metrics SET eligible=false,labels=labels||'{\"blocked\":{}}'::jsonb "
                "WHERE batch_id=%s AND wallet_address=%s AND window_days=30", (batch, wallets[7]))
            await conn.execute("UPDATE smart_money.data_batches SET status='published',published_at=now() WHERE batch_id=%s", (batch,))
            await conn.execute("UPDATE smart_money.active_snapshot SET batch_id=%s", (batch,))
    try:
        yield batch
    finally:
        async with await psycopg.AsyncConnection.connect(database["admin"], autocommit=True) as conn:
            await conn.execute("UPDATE smart_money.active_snapshot SET batch_id=%s", (original,))


async def test_win_rate_actual_sql_edges_and_persisted_response(client, chat, database, wallets, win_rate_batch):
    response = await chat(client, QUESTION)
    result = response.json()
    assert response.status_code == 200 and result["code"] == "OK", result
    assert result["scenario"] == "top_win_rate" and result["data"]["kind"] == "wallet_rank"
    assert result["meta"]["batch_id"] == win_rate_batch and result["meta"]["rag_mode"] is None
    assert result["analysis"] is None
    items = result["data"]["items"]
    expected = [wallets[0], *sorted(wallets[2:4]), wallets[1], wallets[4]]
    assert [r["wallet_address"] for r in items] == expected
    assert [r["rank"] for r in items] == [1, 2, 3, 4, 5]
    assert items[0]["win_rate_percent"] == "100.00" and Decimal(items[0]["pnl_sol"]) < 0
    assert "SMALL_SAMPLE" in items[0]["risk_codes"]
    assert items[-1]["win_rate_percent"] == "66.67"  # SQL owns percentage rounding
    async with await psycopg.AsyncConnection.connect(database["admin"]) as conn:
        stored = await (await conn.execute("SELECT response_payload FROM smart_money.conversation_logs WHERE request_id=%s",
                                           (result["request_id"],))).fetchone()
    assert stored[0]["data"] == result["data"]


async def test_win_rate_fewer_than_five_and_empty_do_not_fill_candidates(client, chat, win_rate_batch):
    result = (await chat(client, QUESTION, parameters={"min_win_rate": "1"})).json()
    assert result["code"] == "OK" and result["meta"]["returned_count"] == 1
    assert len(result["data"]["items"]) == 1
    result = (await chat(client, QUESTION, parameters={"min_trades": 10000})).json()
    assert result["status"] == "no_data" and result["code"] == "NO_DATA"
    assert result["data"]["items"] == []


async def test_win_rate_zero_is_valid_but_null_and_blocked_are_excluded(client, chat, wallets, win_rate_batch):
    result = (await chat(client, "最近30天Solana胜率TOP10钱包地址？")).json()
    items = result["data"]["items"]
    assert result["code"] == "OK" and len(items) == 6, result
    assert items[-1]["wallet_address"] == wallets[8] and items[-1]["win_rate_percent"] == "0.00"
    assert not {wallets[5], wallets[6], wallets[7]} & {r["wallet_address"] for r in items}


@pytest.mark.parametrize("optimized", [False, True])
@pytest.mark.parametrize("window", [30, 180])
async def test_native_jev_win_rate_call_finish_real_database(settings, database, optimized, window):
    config = jev_settings(settings).model_copy(update={"rag_optimization_enabled": optimized})
    endpoint = JevEndpoint()
    model = LiveModel(config, httpx.AsyncClient(transport=httpx.MockTransport(endpoint)))
    async with live_support.database_app(config, model) as live:
        result = (await live.client.post("/v1/chat", json={"request_id": str(uuid4()), "session_id": str(uuid4()), "message": QUESTION.replace("30天", f"{window}天")})).json()
    assert result["code"] == "OK" and result["scenario"] == "top_win_rate", result
    assert [c[0] for c in endpoint.calls] == ["route", "plan", "plan"]
    assert result["analysis"] is None and result["meta"]["rag_mode"] is None
    async with await psycopg.AsyncConnection.connect(database["admin"], row_factory=dict_row) as conn:
        truth = await (await conn.execute(
            "SELECT wallet_address::text address,win_rate::text rate FROM smart_money.wallet_evidence "
            "WHERE batch_id=%s AND window_days=%s AND eligible AND NOT is_blocked AND win_rate IS NOT NULL AND closed_trades>0 "
            "ORDER BY win_rate DESC,closed_trades DESC,wallet_address LIMIT 5", (database["batch"], window))).fetchall()
    assert [(r["wallet_address"], r["win_rate"]) for r in result["data"]["items"]] == [(r["address"], r["rate"]) for r in truth]
