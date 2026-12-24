"""Unknown questions use fixed capability guidance without business/model generation."""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest

from smart_money_agent.llm.providers import MockModel
from smart_money_agent.mock_api import create_mock_app
from smart_money_agent.models import ChatRequest
from smart_money_agent.responses import ChatResponse
from smart_money_agent.routing import Router, UNKNOWN
from smart_money_agent.service import ChatService
from smart_money_agent.settings import Settings

EXPECTED = "你好，我支持查询 Solana 聪明钱收益、找相似钱包、解读交易指标和筛选观察清单，欢迎换个问题试试。"


class RecordingModel(MockModel):
    def __init__(self):
        self.purposes = []

    async def json(self, purpose, payload, deadline):
        self.purposes.append(purpose)
        return await super().json(purpose, payload, deadline)


@pytest.mark.parametrize("question", ["天气怎么样？", "帮我写一首诗", "推荐一家餐厅", "明天有什么电影上映？"])
async def test_real_router_and_service_return_exact_guidance_without_market_reads(question):
    settings = Settings(_env_file=None, reader_dsn="unused", session_dsn="unused")
    model = RecordingModel()
    agent = SimpleNamespace(ainvoke=AsyncMock(side_effect=AssertionError("Unknown question invoked agent")))
    service = ChatService(None, settings, model, agent, SimpleNamespace(emit=Mock()))

    @asynccontextmanager
    async def lock(*args):
        yield None

    sessions = SimpleNamespace(
        lock=lock,
        begin=AsyncMock(return_value=({"created_at": datetime.now(timezone.utc)}, "token")),
        recent=AsyncMock(return_value=[]), bind_context=AsyncMock(), finish=AsyncMock(),
    )
    repository = SimpleNamespace(snapshot=AsyncMock(side_effect=AssertionError("Unknown question read snapshot")))
    service.sessions = sessions
    service.router = Router(settings, model, repository, sessions)
    request = ChatRequest(request_id=uuid4(), session_id=uuid4(), message=question)
    response, status = await service.handle(request, "alice")
    ChatResponse.model_validate(response)
    assert status == 200 and response["status"] == "unknown" and response["code"] == "UNKNOWN_INTENT"
    assert response["message"] == UNKNOWN == EXPECTED and response["intent"] == "unknown"
    assert response["data"] is response["analysis"] is response["meta"]["batch_id"] is None
    assert model.purposes == ["route"]
    repository.snapshot.assert_not_awaited()
    agent.ainvoke.assert_not_awaited()
    sessions.finish.assert_awaited_once()
    assert sessions.finish.await_args.args[-1] == response


@pytest.mark.parametrize("question", ["天气怎么样？", "帮我写一首诗"])
async def test_mock_http_uses_the_same_exact_capability_guidance(question):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_mock_app(api_key="")), base_url="http://mock") as client:
        response = await client.post("/v1/chat", json={"message": question})
    body = response.json()
    assert response.status_code == 200 and body["message"] == EXPECTED
    assert body["code"] == "UNKNOWN_INTENT" and body["status"] == "unknown"
    assert body["data"] is body["analysis"] is body["meta"]["batch_id"] is None
