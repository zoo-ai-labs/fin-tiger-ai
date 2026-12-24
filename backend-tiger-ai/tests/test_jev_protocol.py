"""TypeSafe native HTTP contract; transport doubles never contact the paid API."""

import json
import time
import httpx
import pytest
from smart_money_agent.llm import jev
from smart_money_agent.llm.providers import LiveModel
from smart_money_agent.llm.budget import structured_call
from smart_money_agent.models import BusinessRoute, ToolProposal, SCENARIO_INTENTS
from smart_money_agent.errors import ModelFailure
from smart_money_agent.settings import Settings


def config(**updates):
    return Settings(
        **{
            "reader_dsn": "unused",
            "session_dsn": "unused",
            "model_mode": "live",
            "router_protocol": "typesafe",
            "router_base_url": "https://jev.test/v1/systemone",
            "router_model_id": "jev-latest",
            "router_api_key": "jev-test-key",
            "reasoner_base_url": "https://glm.test/v1",
            "reasoner_model_id": "glm-5.3",
            "reasoner_api_key": "glm-test-key",
            "model_allowed_hosts": ["jev.test", "glm.test"],
            **updates,
        }
    )


def answer(body, selections):
    return {
        "model": "jev-1.14.0",
        "answers": {
            name: {
                "type": "choice",
                "choice": selections[name],
                "confidence": 1.0,
                "probabilities": {
                    option: float(option == selections[name]) for option in question["criteria"]
                },
            }
            for name, question in body["questions"].items()
        },
        "usage": {"input_tokens": 10, "output_tokens": 3},
    }


class TestNativeJevProtocol:
    @pytest.mark.parametrize(
        "base", ["https://jev.test", "https://jev.test/v1", "https://jev.test/v1/systemone"]
    )
    async def test_native_endpoint_and_contract(self, base):
        calls = []

        def handler(request):
            body = json.loads(request.content)
            calls.append(request)
            assert str(request.url) == "https://jev.test/v1/systemone"
            assert request.headers["Authorization"] == "Bearer jev-test-key"
            assert set(body) == {"model", "state", "questions"}
            assert set(body["questions"]) == {"scenario", "window", "limit"}
            assert "messages" not in body and "response_format" not in body
            return httpx.Response(
                200, json=answer(body, {"scenario": "top_wallets", "window": "30", "limit": "5"})
            )

        model = LiveModel(
            config(router_base_url=base), httpx.AsyncClient(transport=httpx.MockTransport(handler))
        )
        try:
            route = await structured_call(
                model, "route", {"question": "Q1"}, time.monotonic() + 3, BusinessRoute
            )
            assert route.intent == "rank_query" and route.window_days == 30 and route.limit == 5
            assert len(calls) == 1 and model.usage[-1] == {"prompt_tokens": 10, "completion_tokens": 3}
        finally:
            await model.close()

    @pytest.mark.parametrize("scenario", list(SCENARIO_INTENTS))
    def test_closed_scenarios_map_to_valid_business_route(self, scenario):
        payload = {"question": "test"}
        body = jev.request_body("jev-latest", "route", payload)
        result = answer(body, {"scenario": scenario, "window": "unspecified", "limit": "unspecified"})
        route = BusinessRoute.model_validate(jev.decode_response(result, body, "route", payload))
        assert route.intent == SCENARIO_INTENTS[scenario] and route.scenario == scenario

    @pytest.mark.parametrize("action", ["call", "finish"])
    async def test_plan_uses_native_choice_and_server_owned_args(self, action):
        payload = {
            "tool_id": "rank_wallets",
            "allowed_args": {"window_days": 30, "limit": 5},
            "completed_calls": 0 if action == "call" else 1,
        }

        def handler(request):
            body = json.loads(request.content)
            assert set(body["questions"]) == {"action"}
            result = answer(body, {"action": action})
            result["answers"]["action"]["tool_id"] = "execute_sql"
            return httpx.Response(200, json=result)

        model = LiveModel(config(), httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        try:
            proposal = await structured_call(model, "plan", payload, time.monotonic() + 3, ToolProposal)
            assert proposal.action == action
            assert proposal.tool_id == ("rank_wallets" if action == "call" else None)
            assert proposal.args == (payload["allowed_args"] if action == "call" else {})
        finally:
            await model.close()

    @pytest.mark.parametrize(
        "bad",
        [
            "missing",
            "unknown_choice",
            "bad_confidence",
            "nan",
            "wrong_type",
            "missing_probability",
            "not_top",
            "sum",
        ],
    )
    async def test_bad_decisions_are_bounded(self, bad):
        calls = []

        def handler(request):
            body = json.loads(request.content)
            calls.append(body)
            result = answer(body, {"scenario": "top_wallets", "window": "30", "limit": "5"})
            selected = result["answers"]["scenario"]
            if bad == "missing":
                result["answers"].pop("window")
            elif bad == "unknown_choice":
                selected["choice"] = "execute_sql"
            elif bad == "bad_confidence":
                selected["confidence"] = True
            elif bad == "nan":
                selected["confidence"] = float("nan")
            elif bad == "wrong_type":
                selected["type"] = "noul"
            elif bad == "missing_probability":
                selected["probabilities"].pop("unknown")
            elif bad == "not_top":
                selected["choice"] = "unknown"
            else:
                selected["probabilities"]["top_wallets"] = 0.2
            return httpx.Response(200, json=result)

        # httpx's JSON encoder rejects NaN; encode it explicitly to test untrusted HTTP bytes.
        def transport(request):
            if bad != "nan":
                return handler(request)
            calls.append({})
            body = json.loads(request.content)
            result = answer(body, {"scenario": "top_wallets", "window": "30", "limit": "5"})
            result["answers"]["scenario"]["confidence"] = float("nan")
            return httpx.Response(200, content=json.dumps(result))

        model = LiveModel(config(), httpx.AsyncClient(transport=httpx.MockTransport(transport)))
        try:
            with pytest.raises(ModelFailure):
                await structured_call(
                    model, "route", {"question": "test"}, time.monotonic() + 3, BusinessRoute, 2
                )
            assert len(calls) == 3
        finally:
            await model.close()
