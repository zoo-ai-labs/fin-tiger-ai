"""Q8/Q9 four-metric contract, SQL truth, model authorization and cache upgrade."""

from decimal import Decimal
from uuid import uuid4

import httpx
import psycopg
import pytest
from psycopg.types.json import Jsonb

from smart_money_agent.api import create_app
from smart_money_agent.facts import FactCatalog, render_analysis
from smart_money_agent.llm.providers import LiveModel, MockModel
from smart_money_agent.responses import ChatResponse
from smart_money_agent.security.output_guard import validate_plan
from smart_money_agent.security.tool_gate import Scope
from smart_money_agent.questions import q6, q9_from_q6 as q9
from test_jev_integration import JevEndpoint, jev_settings

CORE = {"wallet_address", "explorer_url", "pnl_sol", "roi", "win_rate", "trade_count", "evidence_id"}
PROFILE_CODES = {"PROFILE_PERFORMANCE", "PROFILE_ACTIVITY", "PROFILE_CAUTION"}


def question(wallet):
    return f"根据已经查询到的数据，请用3句话概括钱包 {wallet}最近180天的收益、交易次数和数据解读时需要注意的地方。"


async def test_q8_live_adapter_uses_only_four_metrics_and_exactly_three_sentences(settings, chat, wallets):
    settings = settings.model_copy(update={"question_locale": "zh"})
    endpoint = JevEndpoint()
    model = LiveModel(jev_settings(settings), httpx.AsyncClient(transport=httpx.MockTransport(endpoint)))
    app = create_app(jev_settings(settings), model=model)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers={"x-api-key": "test-a"}) as client:
            result = (await chat(client, question(wallets[0]))).json()
    assert result["code"] == "OK", result
    assert result["meta"]["window_days"] == 180
    assert result["meta"]["answer_policy"] == "profile-four-metrics-three-sentences-v1"
    assert result["data"]["kind"] == "wallet_profile"
    assert set(result["data"]["items"][0]) == CORE
    summary = result["analysis"]["summary"]
    assert summary.count("。") == 3 and summary.endswith("。")
    assert all(word in summary for word in ["180天", "已实现盈亏", "ROI", "胜率", "交易次数"])
    assert not any(word in summary for word in ["平仓", "种币", "覆盖", "持有时长", "回撤"])
    assert result["analysis"]["strengths"] == result["analysis"]["risks"] == result["analysis"]["limitations"] == []
    body = next(body for purpose, body, _ in endpoint.calls if purpose == "interpret")
    import json
    payload = json.loads(body["messages"][-1]["content"])
    assert {f["meaning_code"] for f in payload["facts"]} == PROFILE_CODES
    assert [purpose for purpose, _, _ in endpoint.calls] == ["route", "interpret"]


@pytest.mark.parametrize("roi,win_rate,trades,pnl", [
    ("0.25", "0.8", 20, "50"), (None, "0.8", 20, "50"),
    ("-0.5", None, 0, "-10"), (None, None, 0, "0"),
])
async def test_q8_sql_missing_zero_negative_values_need_no_auxiliary_metrics(client, wallets, roi, win_rate, trades, pnl):
    repo = client.app.state.service.repository
    batch, request_id = str(uuid4()), str(uuid4())
    scope = Scope("alice", str(uuid4()), request_id, "wallet_evaluate", "wallet_profile", batch, 180, wallet_address=wallets[0], limit=1)
    # Only core metrics and identity/access fields exist in this temporary SQL source.
    sql = """WITH core_source AS (
        SELECT %(batch_id)s::uuid batch_id,%(wallet_address)s::text wallet_address,180::int window_days,
        %(pnl)s::numeric realized_pnl_sol,%(roi)s::numeric roi,%(win)s::numeric win_rate,
        %(trades)s::int trade_count,false is_blocked)
    """ + repo.profile_template.replace("smart_money.wallet_metrics", "core_source")
    rows = await repo.select(sql, {"batch_id": batch, "wallet_address": wallets[0], "pnl": pnl, "roi": roi, "win": win_rate, "trades": trades, "window_days": 180})
    catalog = FactCatalog(rows, scope)
    assert {f.code for f in catalog.facts.values()} == PROFILE_CODES
    raw = await MockModel().json("interpret", {"scenario": "wallet_profile", "facts": catalog.symbols(), "allowed_verdicts": sorted(catalog.allowed_verdicts)}, 0)
    analysis = render_analysis(validate_plan(raw, catalog, scope), catalog)
    assert analysis["summary"].count("。") == 3
    assert ("ROI缺失" in analysis["summary"] or "ROI和胜率缺失" in analysis["summary"]) == (roi is None)
    assert ("胜率缺失" in analysis["summary"]) == (win_rate is None)
    assert f"交易次数为{trades}次" in analysis["summary"]


async def test_q9_keeps_original_pool_and_returns_only_four_metrics(client, chat):
    sid = uuid4()
    source = (await chat(client, q6(), sid)).json()
    result = (await chat(client, q9(), sid)).json()
    assert result["code"] in {"OK", "NO_DATA"}, result
    ChatResponse.model_validate(result)
    assert result["data"]["kind"] == "wallet_watchlist" and result["analysis"] is None
    assert result["meta"]["source_request_id"] == source["request_id"]
    assert result["meta"]["batch_id"] == source["meta"]["batch_id"]
    assert result["meta"]["answer_policy"] == "watchlist-four-metrics-v1"
    for item in result["data"]["items"]:
        assert set(item) == CORE | {"rank", "reasons", "risk_codes"}
        assert Decimal(item["pnl_sol"]) > 0 and Decimal(item["win_rate"]) > Decimal(".70") and item["trade_count"] >= 2


@pytest.mark.parametrize("scenario", ["wallet_profile", "diverse_watchlist"])
async def test_old_q8_q9_cached_answers_are_not_replayed(client, chat, wallets, database, scenario):
    sid, rid = uuid4(), uuid4()
    if scenario == "diverse_watchlist":
        await chat(client, q6(), sid)
    message = question(wallets[0]) if scenario == "wallet_profile" else q9()
    response = (await chat(client, message, sid, rid)).json()
    response["meta"].pop("answer_policy")
    async with await psycopg.AsyncConnection.connect(database["admin"], autocommit=True) as conn:
        await conn.execute("UPDATE smart_money.conversation_logs SET response_payload=%s WHERE request_id=%s", (Jsonb(response), rid))
    replay = await chat(client, message, sid, rid)
    assert replay.status_code == 409 and replay.json()["code"] == "QUERY_VERSION_CHANGED"


def test_q8_q9_contract_rejects_extra_metrics():
    from smart_money_agent.responses import Data
    from pydantic import ValidationError
    item = {"wallet_address": "4vJ9JU1bJJE96FWSJKvHsmmFADCg4gpZQff4P3bkLKi", "explorer_url": "https://explorer.solana.com/address/4vJ9JU1bJJE96FWSJKvHsmmFADCg4gpZQff4P3bkLKi", "pnl_sol": "1", "roi": None, "win_rate": None, "trade_count": 0, "evidence_id": "test"}
    for kind, extra in [("wallet_profile", {}), ("wallet_watchlist", {"rank": 1, "reasons": [], "risk_codes": []})]:
        for key in ["closed_trades", "token_count", "data_coverage", "features"]:
            with pytest.raises(ValidationError):
                Data(kind=kind, items=[{**item, **extra, key: 123}])
