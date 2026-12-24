import json
import re
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

DISCLAIMER = "内容不构成任何投资建议。"


def validate_address(value):
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    if not isinstance(value, str) or not 32 <= len(value) <= 44 or any(c not in alphabet for c in value):
        raise ValueError("invalid Solana address")
    n = 0
    for c in value:
        n = n * 58 + alphabet.index(c)
    raw = b"\0" * (len(value) - len(value.lstrip("1"))) + n.to_bytes((n.bit_length() + 7) // 8, "big")
    if len(raw) != 32:
        raise ValueError("address must decode to 32 bytes")
    return value


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Parameters(Strict):
    wallet_address: str | None = None
    window_days: Annotated[int, Field(strict=True)] | None = None
    limit: Annotated[int, Field(strict=True, ge=1, le=100)] | None = None
    per_metric_limit: Annotated[int, Field(strict=True, ge=1, le=3)] | None = None
    min_pnl: str | None = Field(default=None, max_length=64)
    min_win_rate: str | None = Field(default=None, max_length=64)
    min_trades: Annotated[int, Field(strict=True, ge=0, le=2_000_000_000)] | None = None

    @field_validator("wallet_address")
    @classmethod
    def address(cls, v):
        return validate_address(v) if v is not None else None

    @field_validator("window_days")
    @classmethod
    def window(cls, v):
        if v is not None and v not in {30, 180}:
            raise ValueError("unsupported window")
        return v

    @field_validator("min_pnl", "min_win_rate")
    @classmethod
    def decimal_string(cls, v, info):
        if v is None:
            return v
        if not re.fullmatch(r"-?\d+(?:\.\d+)?", v) or not Decimal(v).is_finite():
            raise ValueError("finite decimal string required")
        if info.field_name == "min_win_rate" and not Decimal("0") <= Decimal(v) <= Decimal("1"):
            raise ValueError("ratio out of range")
        return v


class ChatRequest(Strict):
    request_id: UUID
    session_id: UUID
    message: str = Field(min_length=1, max_length=4000)
    chain: Literal["solana"] = "solana"
    parameters: Parameters = Field(default_factory=Parameters)

    @field_validator("message")
    @classmethod
    def not_blank(cls, v):
        if not v.strip():
            raise ValueError("message required")
        return v.strip()


class DemoReply(Strict):
    """Dev-only unverified model text, never wallet facts or executable actions."""

    reply: str = Field(min_length=1, max_length=4096)


class RouteResult(Strict):
    intent: Literal["rank_query", "similar_wallet", "wallet_evaluate", "metric_explain", "unknown"]


SCENARIO_INTENTS = {
    "top_wallets": "rank_query",
    "top_win_rate": "rank_query",
    "wallet_period_compare": "rank_query",
    "watchlist": "rank_query",
    "filtered_watchlist": "rank_query",
    "diverse_watchlist": "rank_query",
    "similar_short": "similar_wallet",
    "similar_steady": "similar_wallet",
    "similar_long": "similar_wallet",
    "diverse_wallets": "similar_wallet",
    "similar_multi_view": "similar_wallet",
    "similar_per_metric": "similar_wallet",
    "max_diverse_wallets": "similar_wallet",
    "similar_rerank": "similar_wallet",
    "performance": "wallet_evaluate",
    "wallet_profile": "wallet_evaluate",
    "metric_definitions": "metric_explain",
    "unknown": "unknown",
}


class BusinessRoute(RouteResult):
    """Untrusted model classification; never contains SQL, wallet IDs or permissions."""

    scenario: Literal[
        "top_wallets",
        "top_win_rate",
        "wallet_period_compare",
        "watchlist",
        "filtered_watchlist",
        "diverse_watchlist",
        "similar_short",
        "similar_steady",
        "similar_long",
        "diverse_wallets",
        "similar_multi_view",
        "similar_per_metric",
        "max_diverse_wallets",
        "similar_rerank",
        "performance",
        "wallet_profile",
        "metric_definitions",
        "unknown",
    ]
    window_days: Annotated[int, Field(strict=True)] | None = None
    limit: Annotated[int, Field(strict=True, ge=1, le=100)] | None = None

    @model_validator(mode="after")
    def consistent(self):
        if SCENARIO_INTENTS[self.scenario] != self.intent:
            raise ValueError("intent and scenario mismatch")
        if self.window_days not in {None, 30, 180}:
            raise ValueError("unsupported window")
        if self.scenario in {"unknown", "wallet_period_compare", "metric_definitions"} and self.window_days is not None:
            raise ValueError("scenario has no single window")
        if self.scenario in {"unknown", "metric_definitions"} and self.limit is not None:
            raise ValueError("scenario has no result limit")
        return self


class ToolProposal(Strict):
    action: Literal["call", "finish"]
    tool_id: str | None = None
    args: dict = Field(default_factory=dict)


FactId = Annotated[str, Field(min_length=1, max_length=64)]


class ProfilePoint(Strict):
    category: Literal["performance", "activity", "caution"]
    fact_id: FactId


class InterpretationPlan(Strict):
    verdict: Literal["positive_with_risks", "mixed", "negative", "undetermined"]
    summary_fact_ids: list[FactId] = Field(min_length=1, max_length=5)
    strength_fact_ids: list[FactId] = Field(max_length=5)
    risk_fact_ids: list[FactId] = Field(max_length=5)
    profile_points: list[ProfilePoint] = Field(max_length=3)
    limitation_fact_ids: list[FactId] = Field(max_length=5)


def strict_json(value):
    """Reject duplicate keys and non-JSON numbers before Pydantic sees model output."""
    if len(value.encode()) > 65536:
        raise ValueError("model response too large")

    def pairs(items):
        result = {}
        for key, v in items:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = v
        return result

    def reject_constant(_):
        raise ValueError("nonfinite JSON constant")

    return json.loads(value, object_pairs_hook=pairs, parse_constant=reject_constant)
