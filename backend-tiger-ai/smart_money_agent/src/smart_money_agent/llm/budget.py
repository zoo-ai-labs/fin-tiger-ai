"""A request owns one retry allowance, shared across model purposes and JSON repairs."""

from contextvars import ContextVar
import logging
from dataclasses import dataclass
from pydantic import ValidationError
from smart_money_agent.errors import ModelFailure
from smart_money_agent.observability import observe

logger = logging.getLogger(__name__)


@dataclass
class RetryBudget:
    remaining: int

    def consume(self):
        if self.remaining <= 0:
            return False
        self.remaining -= 1
        return True


NETWORK_BUDGET: ContextVar[RetryBudget | None] = ContextVar("model_network_budget", default=None)


async def structured_call(model, purpose, payload, deadline, schema, repairs=2):
    # JSON/schema 修复与网络重试是两层预算；只反馈固定错误码，不回显原始回答。
    for attempt in range(repairs + 1):
        try:
            with observe(
                "model.structured", as_type="chain", metadata={"purpose": purpose, "repair_attempt": attempt}
            ):
                raw = await model.json(purpose, payload, deadline)
                with observe(
                    "schema.validate",
                    as_type="guardrail",
                    metadata={"purpose": purpose, "repair_attempt": attempt},
                ):
                    return schema.model_validate(raw)
        except ModelFailure as exc:
            if not exc.repairable or attempt == repairs:
                raise
        except (ValidationError, ValueError):
            if attempt == repairs:
                raise ModelFailure("LLM_INVALID_JSON") from None
        payload = {**payload, "validation_error": "INVALID_JSON_OR_SCHEMA"}
        logger.info(
            "model_schema_repair purpose=%s next_attempt=%s max_repairs=%s", purpose, attempt + 1, repairs
        )
    raise ModelFailure("LLM_INVALID_JSON")
