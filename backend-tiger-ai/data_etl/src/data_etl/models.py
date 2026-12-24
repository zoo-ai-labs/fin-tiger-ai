"""The source contract is identical for local fixtures and the future Dune adapter."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Amount = Annotated[Decimal, Field(max_digits=38, decimal_places=12, allow_inf_nan=False)]
Count = Annotated[int, Field(strict=True, ge=0, le=2_000_000_000)]


def validate_address(value: str) -> str:
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    if not 32 <= len(value) <= 44 or any(c not in alphabet for c in value):
        raise ValueError("invalid Solana address")
    n = 0
    for char in value:
        n = n * 58 + alphabet.index(char)
    decoded = (b"\0" * (len(value) - len(value.lstrip("1")))) + n.to_bytes((n.bit_length() + 7) // 8, "big")
    if len(decoded) != 32:
        raise ValueError("address must decode to 32 bytes")
    return value


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", revalidate_instances="always")


class Label(StrictModel):
    confidence: Annotated[Decimal, Field(ge=0, le=1, allow_inf_nan=False)]
    evidence: list[Annotated[str, Field(max_length=128)]] = Field(min_length=1, max_length=10)
    label_version: str = Field(min_length=1, max_length=64)
    source_updated_at: datetime

    @field_validator("source_updated_at")
    @classmethod
    def aware(cls, value):
        if value.tzinfo is None:
            raise ValueError("timezone required")
        return value


class Features(StrictModel):
    vector_inputs: list[Amount] | None = Field(default=None, min_length=16, max_length=16)
    missing_reasons: list[str] = Field(default_factory=list, max_length=16)


class WalletAggregate(StrictModel):
    wallet_address: str
    window_days: Literal[30, 180]
    realized_pnl_sol: Amount
    invested_capital_sol: Annotated[
        Decimal, Field(ge=0, max_digits=38, decimal_places=12, allow_inf_nan=False)
    ]
    winning_closes: Count
    losing_closes: Count
    breakeven_closes: Count
    trade_count: Count
    token_count: Count
    active_days: Count
    data_coverage: Annotated[Decimal, Field(ge=0, le=1, allow_inf_nan=False)]
    eligible: bool
    labels: dict[str, Label]
    features: Features
    exclusion_reasons: list[str] = Field(default_factory=list)

    _address = field_validator("wallet_address")(validate_address)

    @model_validator(mode="after")
    def consistent(self):
        if self.winning_closes + self.losing_closes + self.breakeven_closes > self.trade_count:
            raise ValueError("closes exceed trades")
        if self.token_count > self.trade_count or self.active_days > self.window_days:
            raise ValueError("invalid counts")
        if set(self.labels) - {"short_term", "steady", "blocked", "ordinary", "suspected_bot", "unknown"}:
            raise ValueError("unsupported label")
        if self.eligible and ("blocked" in self.labels or self.data_coverage < Decimal("0.8")):
            raise ValueError("blocked/incomplete wallet cannot be eligible")
        return self


class ResultPage(StrictModel):
    execution_id: str
    as_of: datetime
    total_rows: Count
    next_cursor: str | None
    rows: list[WalletAggregate]
    complete: bool = True
