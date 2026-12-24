import asyncio
import logging
import time
from collections import deque
from smart_money_agent.llm.budget import NETWORK_BUDGET, RetryBudget
import httpx
from smart_money_agent.errors import ModelFailure
from smart_money_agent.models import strict_json
from smart_money_agent.llm.prompts import messages_for
from smart_money_agent.llm import jev
from smart_money_agent.observability import observe, model_attempt, model_usage, capture_content, telemetry_content

logger = logging.getLogger(__name__)


class _RetryModelCall(Exception):
    def __init__(self, delay):
        self.delay = delay


class MockModel:
    """Offline deterministic simulator for CI/demo; never masquerades as a real model call."""

    async def json(self, purpose, payload, deadline):
        logger.info("model_mock_call purpose=%s network=false", purpose)
        if purpose == "demo_reply":
            return {"reply": "[模拟模型]演示分支已接通；当前未执行真实模型生成。"}
        if purpose == "rag_summary":
            from smart_money_agent.rag import sentence

            if payload.get("scenario") == "diverse_wallets":
                claims = payload["claims"]
                return {"summary": "。".join(c["text"] for c in claims) + "。", "claim_ids": [c["claim_id"] for c in claims]}
            claims = sorted(
                payload["claims"],
                key=lambda c: (
                    c["code"] not in {"WINNER_PROFIT", "WINNER_LOSS", "WINNER_BREAKEVEN"},
                    c["code"],
                ),
            )[:2]
            return {"summary": sentence(claims), "claim_ids": [c["claim_id"] for c in claims]}
        if purpose == "route":
            # Offline simulator only; the live path always asks the configured Jev deployment.
            from smart_money_agent.routing import scenario_for
            from smart_money_agent.models import SCENARIO_INTENTS

            scenario = scenario_for(payload["question"]) or "unknown"
            return {"intent": SCENARIO_INTENTS.get(scenario, "unknown"), "scenario": scenario}
        if purpose == "plan":
            if payload["completed_calls"]:
                return {"action": "finish", "tool_id": None, "args": {}}
            return {"action": "call", "tool_id": payload["tool_id"], "args": payload["allowed_args"]}
        facts = payload["facts"]

        def choose(role):
            return [
                f["fact_id"]
                for f in sorted(facts, key=lambda f: f["meaning_code"] != "PERIOD_COMPARISON")
                if role in f["allowed_roles"]
            ][:2]

        points = []
        if payload["scenario"] == "wallet_profile":
            for category in ["performance", "activity", "caution"]:
                points.append(
                    {
                        "category": category,
                        "fact_id": next(f["fact_id"] for f in facts if category in f["profile_categories"]),
                    }
                )
        return {
            "verdict": payload["allowed_verdicts"][0],
            "summary_fact_ids": choose("summary"),
            "strength_fact_ids": choose("strength"),
            "risk_fact_ids": choose("risk"),
            "limitation_fact_ids": choose("limitation"),
            "profile_points": points,
        }

    async def close(self):
        pass


class LiveModel:
    def __init__(self, settings, client=None):
        self.settings = settings
        self.client = client or httpx.AsyncClient(follow_redirects=False, trust_env=False)
        self.router_client = client or httpx.AsyncClient(
            follow_redirects=False, trust_env=settings.router_trust_env
        )
        self.usage = deque(maxlen=128)

    async def close(self):
        await self.client.aclose()
        if self.router_client is not self.client:
            await self.router_client.aclose()

    async def json(self, purpose, payload, deadline):
        if purpose not in {"route", "plan", "interpret", "rag_summary", "demo_reply"}:
            raise ValueError("unsupported model purpose")
        if purpose == "demo_reply" and not (
            self.settings.environment == "dev"
            and self.settings.demo_mode
            and not self.settings.input_guard_enabled
            and not self.settings.unknown_fallback_enabled
        ):
            raise ValueError("demo reply requires explicitly enabled dev demonstration settings")
        decision = purpose in {"route", "plan"}
        client = self.router_client if decision else self.client
        native_jev = decision and self.settings.router_protocol == "typesafe"
        # Jev owns business decisions; GLM interprets facts or provides the explicitly
        # enabled, tool-free classroom reply. Demo replies never control business tools.
        base = self.settings.router_base_url if decision else self.settings.reasoner_base_url
        model = self.settings.router_model_id if decision else self.settings.reasoner_model_id
        key = self.settings.router_api_key if decision else self.settings.reasoner_api_key
        timeout = self.settings.router_timeout if purpose == "route" else self.settings.model_timeout
        # LangChain messages keep control and untrusted data in separate roles.
        messages = messages_for(purpose, payload)
        body = {
            "model": model,
            "messages": [
                {
                    "role": {"system": "system", "human": "user", "ai": "assistant"}[m.type],
                    "content": m.content,
                }
                for m in messages
            ],
            "temperature": 0,
            "max_tokens": self.settings.router_max_tokens if decision else self.settings.reasoner_max_tokens,
            "response_format": {"type": "json_object"},
        }
        if not decision and model.lower().rsplit("/", 1)[-1].startswith("glm-5.3"):
            # GLM-5.3 always reasons; never send thinking.type=disabled.
            body["thinking"] = {"type": "enabled"}
            body["reasoning_effort"] = self.settings.reasoner_reasoning_effort
            body["do_sample"] = False
        url = base.rstrip("/") + "/chat/completions"
        if native_jev:
            body = jev.request_body(model, purpose, payload)
            url = jev.endpoint(base)
        budget = NETWORK_BUDGET.get() or RetryBudget(self.settings.network_retries)
        for attempt in range(self.settings.network_retries + 1):
            logger.info(
                "model_call purpose=%s model=%s protocol=%s attempt=%s",
                purpose,
                model,
                "typesafe" if native_jev else "openai",
                attempt,
            )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ModelFailure("REQUEST_TIMEOUT")
            retry_delay = 0
            model_attempt()
            with observe(
                "llm." + purpose,
                as_type="generation",
                model=model,
                metadata={
                    "purpose": purpose,
                    "attempt": attempt,
                    "protocol": "typesafe" if native_jev else "openai",
                },
            ) as span:
                if capture_content():
                    # Wire payload only: never request headers, URLs or credentials.
                    span.update(input=telemetry_content(body))
                try:
                    response = await client.post(
                        url,
                        headers={"Authorization": "Bearer " + key.get_secret_value()},
                        json=body,
                        timeout=httpx.Timeout(min(timeout, remaining), connect=min(2, remaining)),
                    )
                    span.update(
                        metadata={
                            "purpose": purpose,
                            "attempt": attempt,
                            "http_status": response.status_code,
                        },
                        level="ERROR" if response.status_code >= 400 else "DEFAULT",
                    )
                    # 仅记录状态与用途；不记录 URL 查询串、请求头、提示词或响应正文。
                    logger.info(
                        "model_http_response purpose=%s status=%s attempt=%s",
                        purpose,
                        response.status_code,
                        attempt,
                    )
                    if response.status_code == 429 or response.status_code >= 500:
                        if attempt == self.settings.network_retries or not budget.consume():
                            raise ModelFailure("MODEL_TIMEOUT")
                        retry = response.headers.get("Retry-After", "")
                        delay = (
                            float(retry) if retry.replace(".", "", 1).isdigit() else min(0.1 * 2**attempt, 1)
                        )
                        if delay >= deadline - time.monotonic():
                            raise ModelFailure("REQUEST_TIMEOUT")
                        raise _RetryModelCall(delay)
                    response.raise_for_status()
                    if len(response.content) > 262144:
                        raise ModelFailure("LLM_INVALID_JSON")
                    result = response.json()
                    if capture_content():
                        span.update(output=telemetry_content(result))
                    if not isinstance(result, dict):
                        raise ValueError("model response must be an object")
                    usage = result.get("usage") or {}
                    if native_jev:
                        usage = {
                            "prompt_tokens": usage.get("input_tokens"),
                            "completion_tokens": usage.get("output_tokens"),
                        }
                    self.usage.append(
                        {
                            k: v
                            for k, v in usage.items()
                            if k in {"prompt_tokens", "completion_tokens", "total_tokens"}
                            and type(v) is int
                            and v >= 0
                        }
                    )
                    token_usage = {
                        target: self.usage[-1][source]
                        for source, target in [
                            ("prompt_tokens", "input"),
                            ("completion_tokens", "output"),
                            ("total_tokens", "total"),
                        ]
                        if source in self.usage[-1] and self.usage[-1][source] >= 0
                    }
                    if "total" not in token_usage and {"input", "output"} <= token_usage.keys():
                        token_usage["total"] = token_usage["input"] + token_usage["output"]
                    if token_usage:
                        span.update(usage_details=token_usage)
                        model_usage(token_usage)
                    if native_jev:
                        decoded = jev.decode_response(result, body, purpose, payload)
                    else:
                        choice = result["choices"][0]
                        if choice.get("finish_reason") == "length":
                            # Repeating the same exhausted token budget cannot repair a truncated answer.
                            raise ModelFailure("LLM_INVALID_JSON")
                        decoded = strict_json(choice["message"]["content"])
                    # completed 表示协议/JSON 解析成功，HTTP 200 本身不足以表示可用决策。
                    logger.info(
                        "model_call_completed purpose=%s model=%s usage=%s", purpose, model, self.usage[-1]
                    )
                    return decoded
                except _RetryModelCall as retry:
                    retry_delay = retry.delay
                except ModelFailure as exc:
                    span.update(level="ERROR", status_message=exc.code)
                    raise
                except (httpx.TimeoutException, httpx.NetworkError, httpx.ProxyError) as exc:
                    span.update(level="ERROR", status_message=type(exc).__name__)
                    logger.warning(
                        "model_transient_failure error_type=%s purpose=%s attempt=%s",
                        type(exc).__name__,
                        purpose,
                        attempt,
                        extra={"purpose": purpose, "error_type": type(exc).__name__, "attempt": attempt},
                    )
                    if attempt == self.settings.network_retries or not budget.consume():
                        raise ModelFailure() from None
                    retry_delay = min(0.1 * 2**attempt, max(0, deadline - time.monotonic()))
                except httpx.HTTPStatusError:
                    # Auth, forbidden and invalid provider parameters are never retried.
                    logger.error(
                        "model_permanent_failure purpose=%s status=%s",
                        purpose,
                        response.status_code,
                        extra={"purpose": purpose, "http_status": response.status_code},
                    )
                    raise ModelFailure("LLM_INVALID_JSON") from None
                except (ValueError, KeyError, TypeError, IndexError):
                    span.update(level="ERROR", status_message="LLM_INVALID_JSON")
                    raise ModelFailure("LLM_INVALID_JSON", repairable=True) from None
            with observe(
                "llm.retry_wait",
                metadata={"purpose": purpose, "attempt": attempt, "delay_ms": round(retry_delay * 1000, 3)},
            ):
                await asyncio.sleep(retry_delay)
        raise ModelFailure()
