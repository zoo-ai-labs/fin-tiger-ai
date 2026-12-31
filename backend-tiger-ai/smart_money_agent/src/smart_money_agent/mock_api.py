"""Database-free, prerecorded HTTP responses for FastGPT integration.

The fixtures were captured from the SQL-verified synthetic nine-question run.
This process does not calculate financial metrics, call models or contact Dune.
Use the normal api module for real business behavior and durable sessions.
"""

import argparse
from copy import deepcopy
import hmac
from importlib.resources import files
import json
import logging
import os
import re
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import Field
import uvicorn

from smart_money_agent.api import BodyLimitMiddleware
from smart_money_agent.i18n import localized
from smart_money_agent.locales import active_locale, configured_locale
from smart_money_agent.errors import AgentError
from smart_money_agent.models import ChatRequest, strict_json
from smart_money_agent.responses import ChatResponse, envelope, error_response
from smart_money_agent.routing import scenario_for, UNKNOWN
from smart_money_agent.security.input_guard import InputGuard
from smart_money_agent.metric_definitions import definition_data

logger = logging.getLogger(__name__)
MockCase = Literal["Q1", "Q2", "Q3", "Q4", "Q6", "Q5", "Q7", "Q8", "Q9", "LEGACY_COMPARE", "LEGACY_PERFORMANCE"]


class MockChatRequest(ChatRequest):
    # IDs are optional only on this testing server; returned IDs can be reused by FastGPT.
    request_id: UUID = Field(default_factory=uuid4)
    session_id: UUID = Field(default_factory=uuid4)
    mock_case: MockCase | None = None
    mock_status: Literal["ok", "no_data", "timeout", "server_error"] = "ok"


def select_case(payload: MockChatRequest):
    if payload.mock_case:
        return payload.mock_case
    scenario = scenario_for(payload.message)
    if scenario == "top_wallets":
        window = payload.parameters.window_days
        return (
            "Q2"
            if window == 180
            or (window is None and re.search(r"180\s*(?:天|[dD])|一百八十天", payload.message))
            else "Q1"
        )
    return {
        "top_win_rate": "Q3",
        "wallet_period_compare": "LEGACY_COMPARE",
        "similar_short": "Q4",
        "similar_steady": "Q6",
        "similar_rerank": "Q5",
        "metric_definitions": "Q7",
        "performance": "LEGACY_PERFORMANCE",
        "wallet_profile": "Q8",
        "diverse_watchlist": "Q9",
        "filtered_watchlist": "Q9",
        "watchlist": "Q9",
    }.get(scenario)


def create_mock_app(api_key: str | None = None, *, locale=None):
    """Load only package fixtures; deliberately never construct Settings or Database."""
    default_locale = configured_locale(locale)
    key = os.environ.get("MOCK_API_KEY", "") if api_key is None else api_key
    fixtures = json.loads(
        files("smart_money_agent").joinpath("fixtures/http_mock_responses.json").read_text()
    )
    for response in fixtures.values():
        ChatResponse.model_validate(response)
    app = FastAPI(
        title="Smart Money HTTP Mock", version="1.0", description="固定合成数据，无数据库、Dune或模型调用。"
    )
    app.add_middleware(BodyLimitMiddleware, default_locale=default_locale, error_meta={"is_mock": True, "data_source": "mock_http_fixture"})
    guard = InputGuard()

    def reply(body, status=200):
        # Every response, including errors, explicitly identifies the mock data source.
        body["meta"]["is_mock"] = True
        body["meta"]["data_source"] = "mock_http_fixture"
        language = active_locale.get() or default_locale
        checked = ChatResponse.model_validate(localized(body, language)).model_dump(mode="json")
        return JSONResponse(checked, status_code=status, headers={"Content-Language": language})

    @app.exception_handler(RequestValidationError)
    async def invalid_request(http: Request, exc: RequestValidationError):
        # Never echo invalid input, credentials or internal Pydantic diagnostics.
        logger.info("mock_request_rejected code=INVALID_ARGUMENT")
        return reply(
            error_response(
                AgentError("INVALID_ARGUMENT", "参数不合法：message必填，ID需为UUID，mock_case为Q1–Q9。", 400)
            ),
            400,
        )

    @app.get("/health/ready")
    async def ready():
        return {"status": "ok", "mode": "mock", "database_required": False, "external_calls": False}

    @app.post("/v1/chat", response_model=ChatResponse)
    async def chat(
        payload: MockChatRequest, http: Request, x_api_key: Annotated[str | None, Header()] = None
    ):
        if key and (not x_api_key or not hmac.compare_digest(key, x_api_key)):
            return reply(
                error_response(AgentError("UNAUTHORIZED", "缺少或无效的X-API-Key。", 401), payload), 401
            )
        try:
            strict_json((await http.body()).decode("utf-8"))
            guard.enforce(payload.message)
            if re.search(r"0x[0-9a-fA-F]{40}", payload.message):
                raise AgentError("UNSUPPORTED_CHAIN", "当前仅支持Solana钱包。", 400)
        except (ValueError, UnicodeError):
            return reply(
                error_response(
                    AgentError("INVALID_ARGUMENT", "请求必须为合法且无重复字段的JSON。", 400), payload
                ),
                400,
            )
        except AgentError as exc:
            return reply(error_response(exc, payload), exc.http_status)
        if payload.mock_status in {"timeout", "server_error"}:
            timeout = payload.mock_status == "timeout"
            error = AgentError(
                "MODEL_TIMEOUT" if timeout else "INTERNAL_ERROR",
                "请求处理超时，请稍后重试。" if timeout else "服务暂时不可用，请稍后重试。",
                504 if timeout else 500,
                True,
            )
            return reply(error_response(error, payload), error.http_status)
        case = select_case(payload)
        if case is None:
            return reply(
                envelope(payload, status="unknown", code="UNKNOWN_INTENT", message=UNKNOWN, intent="unknown")
            )
        # Always copy: concurrent callers must not mutate the shared response fixture.
        result = deepcopy(fixtures[case])
        if case == "Q7" and not payload.mock_case:
            result["data"] = definition_data(payload.message)
            result["meta"].update(returned_count=len(result["data"]["items"]), requested_count=len(result["data"]["items"]))
        result["request_id"], result["session_id"] = str(payload.request_id), str(payload.session_id)
        result["meta"]["trace_id"] = uuid4().hex
        result["meta"]["parameter_sources"] = {
            "mock_case": "explicit" if payload.mock_case else "message_rule"
        }
        result["message"] = "已返回结果。"
        if payload.mock_status == "no_data":
            result.update(
                status="no_data",
                code="NO_DATA",
                analysis=None,
                error=None,
                message="当前没有匹配结果。",
            )
            result["data"]["items"] = []
            result["meta"]["returned_count"] = 0
        logger.info("mock_chat request_id=%s case=%s status=%s", payload.request_id, case, result["status"])
        return reply(result)

    return app


def main():
    parser = argparse.ArgumentParser(description="FastGPT HTTP mock; no database or external calls")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8001)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    uvicorn.run(create_mock_app(), host=args.host, port=args.port, proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
