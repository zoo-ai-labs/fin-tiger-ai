"""阶段6（11.5.1）：真实 LangChain/HTTP 适配器与数据库，模型端点是模拟的。
阅读链路：create_app → LiveModel.json → httpx.MockTransport/JevEndpoint
→ jev.decode_response → ToolGate → Repository.query → PostgreSQL。
LiveModel 类名不等于真实外网调用；真实 Jev 独立入口见 test_jev_live.py。
"""

import json
from types import SimpleNamespace
from uuid import uuid4
import httpx
import psycopg
import pytest
import test_jev_live as live_support
from langchain_core.tracers.context import collect_runs
from smart_money_agent.api import create_app
from smart_money_agent.questions import q4, q9, legacy_steady as q6, LEGACY_RERANK as Q5
from smart_money_agent.llm.providers import LiveModel, MockModel
from smart_money_agent.llm.prompts import INTERPRET_EXAMPLES
from smart_money_agent.models import BusinessRoute, InterpretationPlan
from smart_money_agent.settings import Settings

PARAPHRASE = "请为我列出近一个月最能赚钱的五位参与者"


@pytest.mark.parametrize("number", [8])
@pytest.mark.parametrize("case", ["valid", "missing", "wrong_host", "wrong_path", "unauthorized"])
def test_q8_requires_successful_glm_request(number, case):
    """成功分析不能替代GLM调用证据；缺调用、错误端点和鉴权失败都不能通过。"""
    live = SimpleNamespace(
        settings=SimpleNamespace(
            reasoner_base_url="https://reasoner.test/v1",
            reasoner_model_id="glm-5.3",
        )
    )
    observed = [{"provider": "jev", "status": 200}]
    response = {
        "provider": "reasoner",
        "host": "reasoner.test",
        "path": "/v1/chat/completions",
        "status": 200,
    }
    if case == "wrong_host":
        response["host"] = "jev.test"
    elif case == "wrong_path":
        response["path"] = "/v1/systemone"
    elif case == "unauthorized":
        response["status"] = 401
    if case != "missing":
        observed.append(response)
    if case == "valid":
        live_support.assert_model_requests(live, observed, number)
    else:
        with pytest.raises(AssertionError):
            live_support.assert_model_requests(live, observed, number)


@pytest.mark.parametrize(
    "number,scenario,intent,window,limit",
    live_support.LIVE_CASES,
    ids=[f"Q{i}" for i in range(1, 10)],
)
async def test_live_entry_executes_database_and_checks_persisted_evidence(
    settings,
    number,
    scenario,
    intent,
    window,
    limit,
):
    """回归真实联调入口：仅替换付费HTTP端点，仓储、SQL和会话均实际执行。"""
    config = jev_settings(settings)
    model = LiveModel(config, httpx.AsyncClient(transport=httpx.MockTransport(JevEndpoint())))
    async with live_support.database_app(config, model) as live:
        await live_support.exercise_question(live, number, scenario, intent, window, limit)


async def test_live_react_entry_executes_database(settings):
    config = jev_settings(settings)
    model = LiveModel(config, httpx.AsyncClient(transport=httpx.MockTransport(JevEndpoint())))
    async with live_support.database_app(config, model) as live:
        await live_support.test_real_jev_react_call_then_finish(live)


async def test_unknown_entry_uses_real_session_without_market_snapshot(settings, database):
    """即使没有当前市场快照，未知意图仍应返回指定话术并保存请求响应。"""
    config = jev_settings(settings)
    model = LiveModel(config, httpx.AsyncClient(transport=httpx.MockTransport(JevEndpoint())))
    async with await psycopg.AsyncConnection.connect(database["admin"], autocommit=True) as conn:
        previous = await (await conn.execute("SELECT batch_id FROM smart_money.active_snapshot")).fetchone()
        await conn.execute("DELETE FROM smart_money.active_snapshot")
        try:
            async with live_support.database_app(config, model) as live:
                await live_support.exercise_unknown_intent(live)
        finally:
            if previous:
                await conn.execute(
                    "INSERT INTO smart_money.active_snapshot(singleton,batch_id) VALUES(true,%s)",
                    (previous[0],),
                )


def jev_settings(settings):
    return Settings(
        **{
            **settings.model_dump(),
            "model_mode": "live",
            "router_protocol": "typesafe",
            "router_base_url": "https://jev.test/v1/systemone",
            "router_model_id": "jev-deployment",
            "router_api_key": "test-only-router-key",
            "reasoner_base_url": "https://reasoner.test/v1",
            "reasoner_model_id": "glm-5.3",
            "reasoner_api_key": "test-only-reasoner-key",
            "model_allowed_hosts": ["jev.test", "reasoner.test"],
        }
    )


class JevEndpoint:
    def __init__(self, copy_example=False):
        self.calls = []
        self.copy_example = copy_example

    async def __call__(self, request):
        body = json.loads(request.content)
        native = "questions" in body
        payload = body["state"] if native else json.loads(body["messages"][-1]["content"])
        purpose = (
            "plan" if "tool_id" in payload else "route" if body["model"] == "jev-deployment" else "rag_summary" if "claims" in payload else "interpret"
        )
        self.calls.append((purpose, body, request.url.host))
        if purpose == "route" and payload["question"] == PARAPHRASE:
            result = {"intent": "rank_query", "scenario": "top_wallets", "window_days": 30, "limit": 5}
        elif purpose == "interpret" and self.copy_example:
            result = json.loads(INTERPRET_EXAMPLES[0]["output"])
        else:
            result = await MockModel().json(purpose, payload, 0)
        if native:
            selections = (
                {
                    "scenario": result["scenario"],
                    "window": str(result.get("window_days") or "unspecified"),
                    "limit": str(result.get("limit") or "unspecified"),
                }
                if purpose == "route"
                else {"action": result["action"]}
            )
            answers = {
                name: {
                    "type": "choice",
                    "choice": selections[name],
                    "confidence": 1.0,
                    "probabilities": {
                        option: float(option == selections[name]) for option in question["criteria"]
                    },
                }
                for name, question in body["questions"].items()
            }
            return httpx.Response(
                200,
                json={
                    "model": "jev-1.14.0",
                    "answers": answers,
                    "usage": {"input_tokens": 100, "output_tokens": 3},
                },
            )
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(result)}}]})


@pytest.mark.parametrize("entry", INTERPRET_EXAMPLES)
def test_trusted_few_shot_examples_match_output_schema(entry):
    plan = InterpretationPlan.model_validate_json(entry["output"])
    facts = {f["fact_id"]: f for f in json.loads(entry["input"])["facts"]}
    for field, role in [
        ("summary_fact_ids", "summary"),
        ("strength_fact_ids", "strength"),
        ("risk_fact_ids", "risk"),
        ("limitation_fact_ids", "limitation"),
    ]:
        assert all(role in facts[fid]["allowed_roles"] for fid in getattr(plan, field))


async def test_jev_http_routing_runs_all_nine_questions(settings, chat, wallets):
    config = jev_settings(settings)
    endpoint = JevEndpoint()
    model = LiveModel(config, httpx.AsyncClient(transport=httpx.MockTransport(endpoint)))
    app = create_app(config, model)
    wallet = wallets[0]
    questions = [
        (PARAPHRASE, "top_wallets"),
        ("最近180天收益最好的5个高手是谁？", "top_wallets"),
        (f"{wallet}最近30天和180天的表现有什么区别？", "wallet_period_compare"),
        (q4(wallet), "similar_short"),
        (Q5, "similar_rerank"),
        (q6(wallet), "similar_steady"),
        (f"{wallet}这个钱包表现怎么样？", "performance"),
        (f"{wallet}这个钱包有哪些特点，请用3点概括", "wallet_profile"),
        (q9(), "filtered_watchlist"),
    ]
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
            headers={"x-api-key": "test-a"},
        ) as client,
    ):
        session = uuid4()
        with collect_runs() as traces:
            for index, (question, scenario) in enumerate(questions):
                out = (
                    await chat(
                        client, question, session, parameters={"window_days": 30} if index in (6, 7) else None
                    )
                ).json()
                assert out["code"] == "OK" and out["scenario"] == scenario, out
                if index in (0, 1, 8):
                    assert out["analysis"] is None
                if index in (3, 4, 5):
                    assert out["analysis"]["summary"] and out["analysis"]["evidence_ids"]
                if index == 7:
                    assert [p["category"] for p in out["analysis"]["summary_points"]] == [
                        "performance",
                        "activity",
                        "caution",
                    ]

        def payloads(run):
            return [run.inputs, run.outputs] + [v for child in run.child_runs for v in payloads(child)]

        trace_text = str([payloads(run) for run in traces.traced_runs])
        assert PARAPHRASE not in trace_text and wallet not in trace_text
    routes = [body for purpose, body, host in endpoint.calls if purpose == "route"]
    assert len(routes) == 9
    for body in routes:
        assert body["model"] == "jev-deployment"
        assert set(body) == {"model", "state", "questions"}
        assert body["questions"]["scenario"]["type"] == "choice"
        assert "wallet_profile" in body["questions"]["scenario"]["criteria"]
    interpretations = [body for purpose, body, host in endpoint.calls if purpose == "interpret"]
    assert len(interpretations) == 2
    summaries = [body for purpose, body, host in endpoint.calls if purpose == "rag_summary"]
    assert len(summaries) == 3 and all(body["model"] == "glm-5.3" for body in summaries)
    for body in interpretations:
        assert sum(m["role"] == "assistant" for m in body["messages"]) == len(INTERPRET_EXAMPLES)
        payload = json.loads(body["messages"][-1]["content"])
        assert payload["scenario"] in {"performance", "wallet_profile"}
        assert all(f["fact_id"].startswith("F_") for f in payload["facts"])
        assert wallet not in json.dumps(payload) and "pnl_sol" not in json.dumps(payload)
    assert all(
        host == ("jev.test" if purpose in {"route", "plan"} else "reasoner.test")
        for purpose, body, host in endpoint.calls
    )


async def test_copying_few_shot_fact_ids_is_rejected(settings, chat, wallets):
    config = jev_settings(settings)
    endpoint = JevEndpoint(copy_example=True)
    model = LiveModel(config, httpx.AsyncClient(transport=httpx.MockTransport(endpoint)))
    app = create_app(config, model)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
            headers={"x-api-key": "test-a"},
        ) as client,
    ):
        out = (await chat(client, f"{wallets[0]}这个钱包表现怎么样？")).json()
        assert out["status"] == "partial" and out["code"] == "LLM_INVALID_JSON"
        assert out["analysis"] is None and out["data"]["items"][0]["pnl_sol"] == "420.000000000000"
        assert "EX_profit" not in json.dumps(out)
    assert sum(purpose == "interpret" for purpose, body, host in endpoint.calls) == 3


def test_business_route_rejects_unknown_with_slots():
    with pytest.raises(ValueError):
        BusinessRoute(intent="unknown", scenario="unknown", limit=5)
