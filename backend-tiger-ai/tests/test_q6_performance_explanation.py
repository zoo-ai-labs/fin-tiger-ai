"""Q6 explains four metrics; original Top20/representative selection is retained."""
# ruff: noqa: F811
from decimal import Decimal
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
import pytest

from smart_money_agent.api import create_app
from smart_money_agent.diversity import catalog_for, validate_summary
from smart_money_agent.errors import AgentError, PlanRejected
from smart_money_agent.llm.providers import MockModel
from smart_money_agent.models import ChatRequest
from smart_money_agent.routing import Router
from smart_money_agent.security.tool_gate import Scope
from test_rag import active_batch
from test_rag_cases import stage_batch, repository  # noqa: F401
from test_question_routing import FakeRepository

QUESTION = "查询最近30 天Solana已实现盈亏前20钱包，从中选出3个交易表现差异化的钱包，请用两句话概括它们的差异，然后展示各自的指标"
NAMES = ["pnl_sol", "roi", "win_rate", "trade_count"]


@pytest.mark.parametrize("wording", ["两句话", "2句话"])
async def test_sentence_count_does_not_replace_representative_limit(wallets, wording):
    repo = FakeRepository()
    repo.diversity_pool = AsyncMock(return_value=tuple(wallets[:5]))
    router = Router(SimpleNamespace(json_retries=2), MockModel(), repo, None)
    req = ChatRequest(request_id=uuid4(), session_id=uuid4(), message=QUESTION.replace("两句话", wording))
    scope = await router.resolve(req, "alice", None, [], time.monotonic()+2)
    assert (scope.scenario, scope.window_days, scope.limit) == ("diverse_wallets", 30, 3)


async def test_model_cannot_misread_two_sentences_as_two_wallets():
    class WrongCount(MockModel):
        async def json(self, *args):
            return {"intent": "similar_wallet", "scenario": "diverse_wallets", "window_days": 30, "limit": 2}
    repo = FakeRepository()
    router = Router(SimpleNamespace(json_retries=2), WrongCount(), repo, None)
    req = ChatRequest(request_id=uuid4(), session_id=uuid4(), message=QUESTION)
    with pytest.raises(AgentError) as error:
        await router.resolve(req, "alice", None, [], time.monotonic()+2)
    assert error.value.code == "NEEDS_CLARIFICATION" and not repo.requested


async def prepare(stage_batch, wallets, case="complete"):
    async with stage_batch() as (conn, batch):
        await conn.execute("UPDATE smart_money.wallet_metrics SET eligible=false WHERE batch_id=%s", (batch,))
        for i, address in enumerate(wallets[:3]):
            pnl = 100 if case == "equal" else [300, 200, 100][i]
            capital = 1000 if case == "equal" else [1000, 2000, 1000][i]
            wins, losses, trades = (6, 4, 30) if case == "equal" else [(8, 2, 30), (6, 4, 60), (4, 6, 90)][i]
            if case == "zero_negative":
                pnl, capital, wins, losses = -100*i, 1000, 4*i, 10-4*i
            if case == "all_negative":
                pnl, capital = -100*(i+1), 1000
            if case == "different_winners":
                wins, losses = 4+2*i, 6-2*i
            if case == "ties":
                pnl, capital, wins, losses, trades = [(300,1000,8,2,30),(300,1000,8,2,60),(100,500,4,6,60)][i]
            if case == "all_missing" or case == "partial_missing" and i == 1:
                capital = 0
            if case == "all_missing" or case == "partial_missing" and i == 2:
                wins, losses = 0, 0
            await conn.execute(
                "UPDATE smart_money.wallet_metrics SET eligible=true,labels='{}',realized_pnl_sol=%s,"
                "invested_capital_sol=%s,winning_closes=%s,losing_closes=%s,breakeven_closes=0,"
                "trade_count=%s,token_count=1,active_days=1 WHERE batch_id=%s AND wallet_address=%s AND window_days=30",
                (pnl, capital, wins, losses, trades, batch, address))
            vector = [1 if j == i else 0 for j in range(16)]
            await conn.execute(
                "UPDATE smart_money.wallet_vectors SET behavior_vector=%s::vector(16),trusted=true "
                "WHERE batch_id=%s AND wallet_address=%s AND window_days=30", (str(vector), batch, address))
    return batch


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("case", ["complete", "partial_missing", "all_missing", "equal", "zero_negative", "all_negative", "different_winners", "ties"])
async def test_q6_api_explains_only_four_metrics(settings, chat, database, wallets, stage_batch, enabled, case):
    settings = settings.model_copy(update={"question_locale": "zh"})
    batch = await prepare(stage_batch, wallets, case)
    app = create_app(settings.model_copy(update={"rag_optimization_enabled": enabled}))
    async with active_batch(database, batch), app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers={"x-api-key": "test-a"}) as client:
            out = (await chat(client, QUESTION)).json()
    assert out["code"] == "OK", out
    items = out["data"]["items"]
    assert out["scenario"] == "diverse_wallets" and len(items) == 3
    assert {i["wallet_address"] for i in items} == set(wallets[:3])
    assert out["meta"]["candidate_pool_count"] == 3
    diag = out["meta"]["diversity_diagnostics"]
    assert diag["policy_version"] == "diversity-mmr-v1" and diag["style_axes"] == [1, 2, 3]
    assert diag["explanation_policy"] == "win-pnl-first-two-sentences-v1"
    summary = out["analysis"]["summary"]
    sentences = summary.split("。")
    assert len(sentences) == 3 and sentences[-1] == ""
    assert sentences[0].index("胜率") < sentences[0].index("PnL")
    assert sentences[1].index("ROI") < sentences[1].index("交易次数")
    for text in ["PnL", "ROI", "胜率", "交易次数"]:
        assert text in summary
    assert not any(word in summary for word in ["日均交易频率", "活跃日占比", "持有时间", "交易策略"])
    async with await psycopg.AsyncConnection.connect(database["admin"], row_factory=dict_row) as conn:
        for item in items:
            truth = await (await conn.execute(
                "SELECT realized_pnl_sol,roi,win_rate,trade_count,round(roi*100,2)::text AS roi_percent,round(win_rate*100,2)::text AS win_rate_percent FROM smart_money.wallet_metrics "
                "WHERE batch_id=%s AND wallet_address=%s AND window_days=30", (batch, item["wallet_address"]))).fetchone()
            assert [f["name"] for f in item["features"]] == NAMES
            assert item["roi_percent"] == truth["roi_percent"]
            assert item["win_rate_percent"] == truth["win_rate_percent"]
            for field, column in [("pnl_sol", "realized_pnl_sol"), ("roi", "roi"), ("win_rate", "win_rate"), ("trade_count", "trade_count")]:
                feature = next(f for f in item["features"] if f["name"] == field)
                expected = truth[column]
                assert (None if feature["value"] is None else Decimal(feature["value"])) == expected
                assert feature["evidence_id"] == item["evidence_id"] and feature["source"] == "database"
    assert set(out["analysis"]["evidence_ids"]) == {i["evidence_id"] for i in items}
    if case == "complete":
        assert "钱包1的胜率最高，钱包1的PnL最高" in sentences[0]
        assert sentences[1] == "钱包1的ROI最高，钱包3的交易次数最多"
    elif case == "different_winners":
        assert "钱包3的胜率最高，钱包1的PnL最高" in sentences[0]
    elif case == "ties":
        assert "钱包1、钱包2的胜率并列最高" in sentences[0]
        assert "钱包1、钱包2的PnL并列最高" in sentences[0]
        assert "钱包1、钱包2的ROI并列最高" in sentences[1]
        assert "钱包2、钱包3的交易次数并列最多" in sentences[1]
    elif case == "partial_missing":
        assert summary.count("（有1个钱包缺失）") == 2
        assert any(i["roi"] is None for i in items) and any(i["win_rate"] is None for i in items)
    elif case == "all_missing":
        assert "ROI暂无可用数据" in sentences[1] and "胜率暂无可用数据" in sentences[0]
        assert all(i["roi"] is None and i["win_rate"] is None for i in items)
    elif case == "equal":
        assert "均相同" in sentences[0] and "未发现这四项指标上的差异" in sentences[1]
    elif case == "all_negative":
        assert "PnL最高（仍为亏损）" in sentences[0]
        assert "盈利最多" not in summary
    else:
        assert "钱包3的胜率最高，钱包1的PnL最高（盈亏平衡）" in sentences[0]



async def test_single_representative_does_not_invent_a_comparison(settings, wallets, stage_batch):
    batch = await prepare(stage_batch, wallets)
    scope = Scope("alice", str(uuid4()), str(uuid4()), "similar_wallet", "diverse_wallets", batch, 30, limit=1)
    async with repository(settings, mode="optimized") as repo:
        rows = await repo.query("diverse_wallets", scope)
    assert len(rows) == 1 and "无法比较多个钱包" in rows[0]["comparison_text"]
    assert len(rows[0]["performance_items"]) == 4


@pytest.mark.parametrize("fault", ["change_winner", "add_holding", "swap_order", "one_sentence", "extra_sentence"])
async def test_q6_summary_guard_rejects_invented_values_and_behavior(settings, wallets, stage_batch, fault):
    batch = await prepare(stage_batch, wallets)
    scope = Scope("alice", str(uuid4()), str(uuid4()), "similar_wallet", "diverse_wallets", batch, 30, limit=3)
    async with repository(settings, mode="baseline") as repo:
        rows = await repo.query("diverse_wallets", scope)
    claims = catalog_for(scope, rows)
    summary = "。".join(c["text"] for c in claims) + "。"
    raw = {"claim_ids": [c["claim_id"] for c in claims], "summary": summary}
    assert validate_summary(raw, claims)["evidence_ids"]
    raw["summary"] = {
        "change_winner": summary.replace("钱包1", "钱包999", 1),
        "add_holding": summary + "持有时间更短。",
        "swap_order": "。".join(c["text"] for c in reversed(claims)) + "。",
        "one_sentence": "；".join(c["text"] for c in claims) + "。",
        "extra_sentence": summary + "这就是结论。",
    }[fault]
    assert raw["summary"] != summary
    with pytest.raises(PlanRejected):
        validate_summary(raw, claims)


async def test_old_q6_explanation_cache_requires_a_new_request(settings, chat, database, wallets, stage_batch):
    batch = await prepare(stage_batch, wallets)
    app = create_app(settings)
    async with active_batch(database, batch), app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers={"x-api-key": "test-a"}) as client:
            sid, rid = uuid4(), uuid4()
            out = (await chat(client, QUESTION, sid, rid)).json()
            assert out["code"] == "OK", out
            out["meta"]["diversity_diagnostics"].pop("explanation_policy")
            async with await psycopg.AsyncConnection.connect(database["admin"], autocommit=True) as conn:
                await conn.execute("UPDATE smart_money.conversation_logs SET response_payload=%s WHERE request_id=%s", (Jsonb(out), rid))
            response = await chat(client, QUESTION, sid, rid)
            assert response.status_code == 409 and response.json()["code"] == "QUERY_VERSION_CHANGED"
