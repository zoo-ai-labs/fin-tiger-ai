"""LangChain integration for the configured Jev routing deployment.

Raw user text stays in a request-local closure, outside Runnable callback payloads.
"""

import logging
from langchain_core.runnables import RunnableLambda
from smart_money_agent.errors import AgentError, ModelFailure
from smart_money_agent.llm.budget import structured_call
from smart_money_agent.models import BusinessRoute
from smart_money_agent.observability import traced

logger = logging.getLogger(__name__)


class JevRouter:
    def __init__(self, settings, model):
        self.settings, self.model = settings, model

    async def classify(self, request, recent, deadline):
        # 注入的 model 可能是 MockModel/JevDouble；只有 LiveModel 才会进入 HTTP 适配器。
        decision = None

        @traced("langchain.jev_route", as_type="chain")
        async def classify(control):
            nonlocal decision
            try:
                decision = await structured_call(
                    self.model,
                    "route",
                    {
                        "question": request.message,
                        "parameters": request.parameters.model_dump(exclude_none=True),
                        "recent": [
                            {
                                k: row["context_summary"][k]
                                for k in ("scenario", "window_days")
                                if k in row["context_summary"]
                            }
                            for row in recent[:5]
                        ],
                        "response_schema": BusinessRoute.model_json_schema(),
                    },
                    deadline,
                    BusinessRoute,
                    self.settings.json_retries,
                )
            except ModelFailure as exc:
                if exc.code == "LLM_INVALID_JSON":
                    raise ModelFailure("ROUTE_FAILED") from None
                raise
            except AgentError:
                raise
            except Exception:
                raise ModelFailure("ROUTE_FAILED") from None
            return {**control, "intent": decision.intent, "scenario": decision.scenario}

        await RunnableLambda(classify, name="jev_route").ainvoke(
            {"request_id": str(request.request_id)},
            config={"metadata": {"purpose": "route"}},
        )
        logger.info(
            "route_classified request_id=%s adapter=%s scenario=%s intent=%s",
            request.request_id,
            type(self.model).__name__,
            decision.scenario,
            decision.intent,
        )
        return decision
