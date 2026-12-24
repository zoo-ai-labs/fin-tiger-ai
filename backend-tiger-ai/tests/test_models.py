"""阶段7（11.5.1）：模型适配、协议解析与有界重试。
阅读链路：LiveModel.json → MockTransport → jev.decode_response/strict_json；
structured_call → schema 校验/有限修复，NETWORK_BUDGET 限制共享网络重试。
少数用例使用 settings/client 查真实数据库；本文件的外部模型响应均为替身。
"""

import json
import time
import httpx
import pytest
from smart_money_agent.settings import Settings
from smart_money_agent.llm.providers import LiveModel, MockModel
from smart_money_agent.llm.budget import NETWORK_BUDGET, RetryBudget, structured_call
from smart_money_agent.models import RouteResult, InterpretationPlan
from smart_money_agent.errors import ModelFailure
from smart_money_agent.api import create_app


def live_settings(**updates):
    defaults = dict(
        reader_dsn="unused",
        session_dsn="unused",
        model_mode="live",
        router_protocol="openai",
        router_base_url="https://model.test/v1",
        reasoner_base_url="https://model.test/v1",
        router_model_id="router",
        reasoner_model_id="reasoner",
        router_api_key="secret-test",
        reasoner_api_key="secret-test",
        model_allowed_hosts=["model.test"],
    )
    return Settings(**{**defaults, **updates})


@pytest.mark.parametrize(
    "url",
    [
        "http://model.test/v1",
        "https://evil.test/v1",
        "https://secret@model.test/v1",
        "https://model.test/v1?key=secret",
    ],
)
def test_live_endpoint_allowlist(url):
    with pytest.raises(ValueError):
        live_settings().model_copy(update={"reasoner_base_url": url}).validate_deployment()


async def test_model_transient_retry_and_usage():
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) < 3:
            return httpx.Response(503)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"intent":"unknown"}'}}],
                "usage": {"total_tokens": 9},
            },
        )

    model = LiveModel(live_settings(), httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    try:
        out = await model.json("route", {"question": "weather"}, time.monotonic() + 3)
        assert out == {"intent": "unknown"} and len(calls) == 3 and model.usage[-1]["total_tokens"] == 9
        body = json.loads(calls[0].content)
        assert body["messages"][0]["role"] == "system"
        assert "thinking" not in body and "reasoning_effort" not in body
    finally:
        await model.close()


@pytest.mark.parametrize("status", [400, 401, 403])
async def test_model_permanent_error_no_retry(status):
    calls = []

    def handler(r):
        calls.append(r)
        return httpx.Response(status, json={"error": "secret-provider-detail"})

    model = LiveModel(live_settings(), httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    with pytest.raises(ModelFailure) as error:
        await model.json("route", {}, time.monotonic() + 3)
    assert len(calls) == 1 and "secret" not in str(error.value)
    await model.close()


async def test_malformed_json_repairs_are_bounded():
    calls = []

    def handler(r):
        calls.append(r)
        text = "not json" if len(calls) < 3 else '{"intent":"unknown"}'
        return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})

    model = LiveModel(live_settings(), httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    route = await structured_call(model, "route", {}, time.monotonic() + 3, RouteResult, 2)
    assert route.intent == "unknown" and len(calls) == 3
    await model.close()


async def test_glm53_parameters_and_reasoning_are_isolated(caplog):
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": '{"intent":"unknown"}',
                            "reasoning_content": "private-reasoning-marker",
                        },
                    }
                ]
            },
        )

    settings = live_settings(
        router_model_id="jev-decision",
        reasoner_model_id="glm-5.3",
        reasoner_reasoning_effort="high",
        router_max_tokens=4096,
        reasoner_max_tokens=8192,
    )
    model = LiveModel(settings, httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    try:
        result = await model.json("interpret", {"question": "test"}, time.monotonic() + 3)
        assert result == {"intent": "unknown"} and len(calls) == 1
        body = calls[0]
        assert body["thinking"] == {"type": "enabled"} and body["do_sample"] is False
        assert body["reasoning_effort"] == "high"
        assert body["max_tokens"] == 8192 and body["model"] == "glm-5.3"
        assert body["response_format"] == {"type": "json_object"}
        assert "private-reasoning-marker" not in caplog.text
    finally:
        await model.close()


async def test_glm_truncated_output_is_not_repaired_with_same_budget():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "length",
                        "message": {"content": '{"intent":"unknown"}'},
                    }
                ]
            },
        )

    model = LiveModel(
        live_settings(reasoner_model_id="glm-5.3"), httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    try:
        with pytest.raises(ModelFailure) as exc:
            await structured_call(model, "interpret", {}, time.monotonic() + 3, InterpretationPlan, 2)
        assert exc.value.code == "LLM_INVALID_JSON" and len(calls) == 1
    finally:
        await model.close()


@pytest.mark.parametrize(
    "field,value",
    [
        ("reasoner_reasoning_effort", "disabled"),
        ("router_max_tokens", 0),
        ("reasoner_max_tokens", 16385),
    ],
)
def test_glm_configuration_rejects_unsupported_options(field, value):
    with pytest.raises(ValueError):
        live_settings(**{field: value})


@pytest.mark.parametrize("purpose", ["route", "plan"])
async def test_all_decisions_use_jev_endpoint_and_key(purpose):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    config = live_settings(
        router_base_url="https://jev.test/v1",
        router_model_id="jev-decision",
        router_api_key="jev-test-key",
        reasoner_base_url="https://glm.test/api/paas/v4",
        reasoner_model_id="glm-5.3",
        reasoner_api_key="glm-test-key",
        model_allowed_hosts=["jev.test", "glm.test"],
        router_max_tokens=1024,
        reasoner_max_tokens=4096,
    )
    model = LiveModel(config, httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    try:
        await model.json(purpose, {}, time.monotonic() + 3)
        assert len(calls) == 1
        request = calls[0]
        body = json.loads(request.content)
        assert request.url.host == "jev.test" and body["model"] == "jev-decision"
        assert request.headers["Authorization"] == "Bearer jev-test-key"
        assert body["max_tokens"] == 1024 and "thinking" not in body and "reasoning_effort" not in body
    finally:
        await model.close()


@pytest.mark.parametrize("trust_env", [False, True])
async def test_proxy_environment_is_opt_in_and_only_for_jev(monkeypatch, trust_env):
    real_client = httpx.AsyncClient
    clients = []
    requests = []
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.test:8080")

    def factory(**kwargs):
        index = len(clients)

        def handler(request):
            requests.append((index, json.loads(request.content)["model"]))
            return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

        assert kwargs["follow_redirects"] is False
        client = real_client(**kwargs, transport=httpx.MockTransport(handler))
        clients.append((client, kwargs["trust_env"]))
        return client

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    model = LiveModel(live_settings(router_trust_env=trust_env))
    try:
        for purpose in ("route", "plan", "interpret"):
            await model.json(purpose, {}, time.monotonic() + 3)
        assert requests == [(1, "router"), (1, "router"), (0, "reasoner")]
        assert [flag for client, flag in clients] == [False, trust_env]
    finally:
        await model.close()
    assert all(client.is_closed for client, flag in clients)


async def test_proxy_failure_is_bounded_and_sanitized(caplog):
    calls = []

    def handler(request):
        calls.append(request)
        raise httpx.ProxyError("private-proxy-credential-must-not-leak")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False)
    model = LiveModel(live_settings(router_trust_env=True), client)
    try:
        with pytest.raises(ModelFailure) as exc:
            await model.json("route", {}, time.monotonic() + 3)
        assert len(calls) == 3 and exc.value.code == "MODEL_TIMEOUT"
        assert "private-proxy-credential" not in caplog.text
        assert "error_type=ProxyError" in caplog.text
    finally:
        await model.close()


@pytest.mark.parametrize("model_id", ["glm-5.3", "GLM-5.3", "z-ai/glm-5.3"])
def test_glm53_cannot_be_configured_as_decision_model(model_id):
    with pytest.raises(ValueError, match="interpretation-only"):
        live_settings(router_model_id=model_id)


async def test_retry_after_does_not_overrun_total_budget():
    calls = []

    def handler(r):
        calls.append(r)
        return httpx.Response(429, headers={"Retry-After": "60"})

    model = LiveModel(live_settings(), httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    started = time.monotonic()
    with pytest.raises(ModelFailure):
        await model.json("route", {}, started + 0.3)
    assert len(calls) == 1 and time.monotonic() - started < 0.5
    await model.close()


async def test_shared_network_budget_across_model_purposes():
    calls = []

    def handler(r):
        calls.append(r)
        return httpx.Response(503)

    model = LiveModel(live_settings(), httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    token = NETWORK_BUDGET.set(RetryBudget(2))
    try:
        for purpose in ["route", "plan", "interpret"]:
            with pytest.raises(ModelFailure):
                await model.json(purpose, {}, time.monotonic() + 3)
        assert len(calls) == 5  # initial call for each purpose + only two retries in the whole request
    finally:
        NETWORK_BUDGET.reset(token)
        await model.close()


class ToolAttack(MockModel):
    async def json(self, purpose, payload, deadline):
        if purpose == "plan":
            return {"action": "call", "tool_id": "send_transaction", "args": {"amount": "100"}}
        return await super().json(purpose, payload, deadline)


async def test_compromised_planner_cannot_execute_unregistered_tool(settings, chat, database):
    app = create_app(settings, ToolAttack())
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
            headers={"x-api-key": "test-a"},
        ) as c,
    ):
        r = await chat(c, "最近30天收益最好的5个高手是谁？")
        assert r.status_code == 403 and r.json()["code"] == "FORBIDDEN"


class BrokenFinish(MockModel):
    async def json(self, purpose, payload, deadline):
        if purpose == "plan" and payload["completed_calls"]:
            return {"action": "finish", "unapproved": "999"}
        return await super().json(purpose, payload, deadline)


class LoopedPlanner(MockModel):
    async def json(self, purpose, payload, deadline):
        if purpose == "plan":
            return {"action": "call", "tool_id": payload["tool_id"], "args": payload["allowed_args"]}
        return await super().json(purpose, payload, deadline)


@pytest.mark.parametrize(
    "model,code", [(BrokenFinish(), "LLM_INVALID_JSON"), (LoopedPlanner(), "AGENT_LIMIT")]
)
async def test_later_planner_failure_keeps_authorized_sql_only(settings, chat, model, code):
    app = create_app(settings, model)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
            headers={"x-api-key": "test-a"},
        ) as c,
    ):
        out = (await chat(c, "最近30天收益最好的5个交易高手是谁？")).json()
        assert out["status"] == "partial" and out["code"] == code
        assert out["analysis"] is None and len(out["data"]["items"]) == 5
        assert "999" not in str(out["analysis"])


@pytest.mark.parametrize("error_type", [httpx.ConnectError, httpx.ReadTimeout])
async def test_network_exception_retry_is_bounded_and_sanitized(error_type, caplog):
    calls = []

    def handler(request):
        calls.append(request)
        raise error_type("credential-or-prompt-must-not-leak", request=request)

    model = LiveModel(live_settings(), httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    try:
        with pytest.raises(ModelFailure):
            await model.json("route", {}, time.monotonic() + 3)
        assert len(calls) == 3 and "credential-or-prompt" not in caplog.text
        assert f"error_type={error_type.__name__}" in caplog.text
        assert error_type.__name__ in str(caplog.records[0].__dict__)
    finally:
        await model.close()
