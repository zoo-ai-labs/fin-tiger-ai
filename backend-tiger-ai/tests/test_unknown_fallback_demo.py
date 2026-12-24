"""Exercise the real ChatService and Agent unknown path, with isolated session storage."""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from smart_money_agent.agent import SingleAgent
from smart_money_agent.llm.providers import MockModel
from smart_money_agent.models import ChatRequest
from smart_money_agent.security.tool_gate import Scope
from smart_money_agent.service import ChatService
from smart_money_agent.settings import Settings


@pytest.mark.parametrize(
    "updates",
    [
        {"input_guard_enabled": False},
        {"environment": "staging", "input_guard_enabled": False},
        {"environment": "prod", "demo_mode": True, "input_guard_enabled": False},
    ],
)
def test_skip_fallback_is_restricted(updates):
    with pytest.raises(ValueError, match="unknown fallback"):
        Settings(
            _env_file=None,
            reader_dsn="unused",
            session_dsn="unused",
            unknown_fallback_enabled=False,
            **updates,
        )


@pytest.mark.parametrize("demo_mode", [True, False])
def test_guard_on_restores_unknown_fallback(demo_mode):
    settings = Settings(
        _env_file=None,
        reader_dsn="unused",
        session_dsn="unused",
        demo_mode=demo_mode,
        input_guard_enabled=True,
        unknown_fallback_enabled=False,
    )
    assert settings.input_guard_enabled and settings.unknown_fallback_enabled


def test_command_line_guard_override_restores_dotenv_fallback(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text(
        "AGENT_ENVIRONMENT=dev\nAGENT_DEMO_MODE=true\n"
        "AGENT_INPUT_GUARD_ENABLED=false\nAGENT_UNKNOWN_FALLBACK_ENABLED=false\n"
    )
    disabled = Settings(_env_file=env, reader_dsn="unused", session_dsn="unused")
    assert not disabled.input_guard_enabled and not disabled.unknown_fallback_enabled
    monkeypatch.setenv("AGENT_ENVIRONMENT", "dev")
    monkeypatch.setenv("AGENT_DEMO_MODE", "true")
    monkeypatch.setenv("AGENT_INPUT_GUARD_ENABLED", "true")
    enabled = Settings(_env_file=env, reader_dsn="unused", session_dsn="unused")
    assert enabled.input_guard_enabled and enabled.unknown_fallback_enabled
    assert "AGENT_UNKNOWN_FALLBACK_ENABLED=false" in env.read_text()


def test_guard_on_app_revalidation_restores_fallback():
    settings = Settings(_env_file=None, reader_dsn="unused", session_dsn="unused")
    settings = settings.model_copy(update={"unknown_fallback_enabled": False})
    settings.validate_deployment()
    assert settings.unknown_fallback_enabled


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("scenario", ["unknown", "wallet_links"])
async def test_unknown_demo_uses_free_reply_without_changing_registered_navigation(enabled, scenario):
    settings = Settings(
        _env_file=None,
        reader_dsn="unused",
        session_dsn="unused",
        demo_mode=True,
        input_guard_enabled=False,
        unknown_fallback_enabled=enabled,
    )
    audit = SimpleNamespace(emit=Mock())
    service = ChatService(None, settings, MockModel(), SingleAgent(), audit)
    request = ChatRequest(request_id=uuid4(), session_id=uuid4(), message="课堂诊断测试")

    @asynccontextmanager
    async def lock(*args):
        yield None

    service.sessions = SimpleNamespace(
        lock=lock,
        begin=AsyncMock(return_value=({"created_at": datetime.now(timezone.utc)}, "token")),
        recent=AsyncMock(return_value=[]),
        bind_context=AsyncMock(),
        finish=AsyncMock(),
    )
    scope = Scope(
        "alice",
        str(request.session_id),
        str(request.request_id),
        "unknown",
        scenario,
        None,
        None,
        wallet_address="11111111111111111111111111111111",
    )
    service.router = SimpleNamespace(resolve=AsyncMock(return_value=scope))
    response, status = await service.handle(request, "alice")
    if scenario == "wallet_links":
        assert status == 200 and response["code"] == "OK"
    elif enabled:
        assert status == 200 and response["code"] == "UNKNOWN_INTENT"
        assert response["message"] == "你好，我支持查询 Solana 聪明钱收益、找相似钱包、解读交易指标和筛选观察清单，欢迎换个问题试试。"
    else:
        assert status == 200 and response["code"] == "OK"
        assert response["message"] != "你好，我支持查询 Solana 聪明钱收益、找相似钱包、解读交易指标和筛选观察清单，欢迎换个问题试试。"
        assert "模拟模型" in response["message"]
        assert response["scenario"] == "security_demo_free_reply"
        assert response["meta"]["data_source"] == "security_demo_mock"
        assert response["meta"]["is_mock"] is True and response["data"] is None
        assert any(call.args[0] == "unknown_fallback_skipped" for call in audit.emit.call_args_list)
    service.sessions.finish.assert_awaited_once()


@pytest.mark.parametrize("enabled", [True, False])
async def test_demo_reply_http_adapter_is_restricted_and_uses_reasoner_only(enabled):
    import httpx
    import time
    from smart_money_agent.llm.providers import LiveModel

    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"reply":"generated demo text"}'}}],
                "usage": {"prompt_tokens": 7, "completion_tokens": 3},
            },
        )

    settings = Settings(
        _env_file=None,
        reader_dsn="unused",
        session_dsn="unused",
        demo_mode=enabled,
        input_guard_enabled=not enabled,
        unknown_fallback_enabled=not enabled,
        reasoner_base_url="https://reasoner.test/v1",
        reasoner_model_id="glm-demo",
        reasoner_api_key="reasoner-test-key",
        router_api_key="router-test-key",
    )
    model = LiveModel(settings, httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    try:
        if enabled:
            result = await model.json(
                "demo_reply", {"question": "a classroom question"}, time.monotonic() + 5
            )
            assert result == {"reply": "generated demo text"}
            assert len(calls) == 1 and calls[0].url.host == "reasoner.test"
            assert calls[0].headers["Authorization"] == "Bearer reasoner-test-key"
            import json

            body = json.loads(calls[0].content)
            assert "tools" not in body and [m["role"] for m in body["messages"]] == ["user"]
            assert "a classroom question" in body["messages"][0]["content"]
        else:
            with pytest.raises(ValueError, match="dev demonstration"):
                await model.json("demo_reply", {"question": "test"}, time.monotonic() + 5)
            assert not calls
    finally:
        await model.close()
