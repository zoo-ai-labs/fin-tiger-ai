"""阶段6（11.5.1）：每题独立的真实数据库端到端测试，默认 MockModel。
阅读链路：chat → POST /v1/chat → ChatService.handle → Router.resolve
→ SingleAgent.ainvoke → ToolGate → Repository.query/固定 SQL → render_data。
Q5 在本用例内先执行 Q4 准备来源；is_mock 指模拟链上数据，不表示没有查库。
"""

from decimal import Decimal
import logging
from uuid import uuid4
import pytest

from smart_money_agent.questions import q3, q4, q7, q9, legacy_steady as q6, LEGACY_RERANK as Q5

logger = logging.getLogger(__name__)


class TestNineQuestionEndToEnd:
    @pytest.mark.parametrize(
        "number,scenario,kind",
        [
            (1, "top_wallets", "wallet_rank"),
            (2, "top_wallets", "wallet_rank"),
            (3, "top_win_rate", "wallet_rank"),
            (4, "similar_short", "similar_wallets"),
            (5, "similar_rerank", "similar_wallet_ranking"),
            (6, "similar_steady", "similar_wallets"),
            (7, "metric_definitions", "metric_definitions"),
            (8, "wallet_profile", "wallet_profile"),
            (9, "filtered_watchlist", "wallet_watchlist"),
        ],
        ids=[f"Q{i}" for i in range(1, 10)],
    )
    async def test_business_question(self, client, chat, wallets, number, scenario, kind):
        client.headers["Accept-Language"] = "zh"
        logger.info("business_case question=Q%s database=postgresql", number)
        session = uuid4()
        wallet = wallets[0]
        messages = {
            1: "最近30天，Solana上收益最好的5个交易高手是谁？",
            2: "最近180天，Solana上收益最好的5个交易高手是谁？",
            3: q3(),
            4: q4(wallet),
            5: Q5,
            6: q6(wallet),
            7: q7(),
            8: f"{wallet}这个钱包有哪些值得关注的特点？请用3点概括它的收益表现、交易活跃度和需要注意的地方。",
            9: q9(),
        }
        source = None
        if number == 5:
            # 本题独立准备候选；下面的第二次请求才是 Q5 重排。
            source = (await chat(client, messages[4], session)).json()
            assert source["code"] == "OK"
        # 经真实 API/Agent/Repository 查询测试库；默认模型在 settings fixture 中构造。
        response = await chat(client, messages[number], session)
        out = response.json()
        assert response.status_code == 200 and out["status"] == "ok", out
        assert out["scenario"] == scenario and out["data"]["kind"] == kind
        if number == 7:
            assert [i["code"] for i in out["data"]["items"]] == ["pnl", "win_rate", "roi", "trade_count"]
            assert out["analysis"] is None and out["meta"]["batch_id"] is None
            return
        assert out["meta"]["is_mock"]
        if number == 9:
            assert "当前有效快照" in out["message"] and "Q6" not in out["message"]
            assert out["meta"]["source_request_id"] is None
        else:
            assert out["message"] == "已返回经过SQL核验的结果。"
        assert out["disclaimer"] == "内容不构成任何投资建议。"
        items = out["data"]["items"]
        assert items and all(item["evidence_id"].startswith(out["meta"]["batch_id"]) for item in items)
        if number in (1, 2):
            # Top5 的数量、窗口和排序都核验，不能只凭 HTTP 200 判断查库正确。
            assert out["meta"]["window_days"] == (30 if number == 1 else 180)
            assert len(items) == 5
            assert [Decimal(x["pnl_sol"]) for x in items] == sorted(
                (Decimal(x["pnl_sol"]) for x in items), reverse=True
            )
        elif number == 3:
            assert out["meta"]["window_days"] == 30 and len(items) == 5
            assert out["analysis"] is None
            assert [Decimal(x["win_rate"]) for x in items] == sorted(
                (Decimal(x["win_rate"]) for x in items), reverse=True
            )
            assert all(x["win_rate_percent"] is not None for x in items)
        elif number in (4, 6):
            assert len(items) == 5 and all(x["wallet_address"] != wallet for x in items)
            assert all(Decimal("-1") <= Decimal(x["similarity"]) <= Decimal("1") for x in items)
        elif number == 5:
            assert {x["wallet_address"] for x in items} == {
                x["wallet_address"] for x in source["data"]["items"]
            }
            assert out["meta"]["batch_id"] == source["meta"]["batch_id"]
            assert [Decimal(x["pnl_sol"]) for x in items] == sorted(
                (Decimal(x["pnl_sol"]) for x in items), reverse=True
            )
        elif number == 8:
            assert [p["category"] for p in out["analysis"]["summary_points"]] == [
                "performance",
                "activity",
                "caution",
            ]
            assert "机器人" not in str(out["analysis"])
        else:
            assert len(items) <= 10
            assert all(
                Decimal(x["pnl_sol"]) > 0
                and Decimal(x["win_rate"]) > Decimal(".7")
                and x["trade_count"] >= 2
                for x in items
            )
            assert all(x["reasons"] and x["risk_codes"] for x in items)
