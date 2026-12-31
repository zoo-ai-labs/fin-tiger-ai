"""Only this module maps SQL strings into the public response. It performs no business arithmetic."""

from typing import Literal
from pydantic import Field, model_validator, field_validator
from smart_money_agent.models import Strict, validate_address, DISCLAIMER


class Feature(Strict):
    name: str
    value: str | None
    unit: str
    source: Literal["database", "user_reported"]
    evidence_id: str


class WalletLink(Strict):
    wallet_address: str
    explorer_url: str
    _address = field_validator("wallet_address")(validate_address)

    @model_validator(mode="after")
    def safe_link(self):
        if self.explorer_url != "https://explorer.solana.com/address/" + self.wallet_address:
            raise ValueError("unapproved explorer URL")
        return self


class Metrics(WalletLink):
    pnl_sol: str
    roi: str | None
    win_rate: str | None
    trade_count: int
    evidence_id: str


class RankItem(Metrics):
    rank: int
    closed_trades: int
    token_count: int
    data_coverage: str
    reasons: list[str]
    risk_codes: list[str]
    win_rate_percent: str | None = None


class WatchlistItem(Metrics):
    rank: int
    reasons: list[str]
    risk_codes: list[str]


class ComparisonItem(WalletLink):
    window_days: Literal[30, 180]
    available: bool
    pnl_sol: str | None
    roi: str | None
    win_rate: str | None
    trade_count: int | None
    data_coverage: str | None
    missing_reasons: list[str]
    evidence_id: str | None


class SimilarItem(Metrics):
    rank: int
    similarity: str
    cosine_distance: str


class MultiViewItem(Metrics):
    rank: int
    matched_views: list[Literal["pnl_roi", "win_rate_trade_count"]] = Field(min_length=1, max_length=2)
    view_matches: dict[str, dict]


class PerMetricItem(Metrics):
    rank: int
    matched_metrics: list[Literal["pnl_sol", "roi", "win_rate", "trade_count"]] = Field(min_length=1, max_length=4)
    metric_differences: dict[str, str]


class MaxDiversityItem(Metrics):
    rank: int
    pnl_rank: int = Field(ge=1, le=20)


class DiversityItem(Metrics):
    rank: int
    pnl_rank: int = Field(ge=1, le=20)
    selection_score: str
    style_description: str
    features: list[Feature] = Field(min_length=4, max_length=4)
    roi_percent: str | None = None
    win_rate_percent: str | None = None


class RerankItem(Metrics):
    rank: int
    similarity: str


class EvaluationItem(Metrics):
    closed_trades: int
    token_count: int
    data_coverage: str
    features: list[Feature]


class MetricDefinitionItem(Strict):
    code: Literal["pnl", "win_rate", "roi", "trade_count"]
    name: str
    meaning: str


ITEM_TYPES = {
    "multi_view_wallets": MultiViewItem,
    "metric_nearest_wallets": PerMetricItem,
    "max_diverse_wallets": MaxDiversityItem,
    "wallet_profile": Metrics,
    "wallet_watchlist": WatchlistItem,
    "wallet_rank": RankItem,
    "wallet_period_comparison": ComparisonItem,
    "similar_wallets": SimilarItem,
    "similar_wallet_ranking": RerankItem,
    "wallet_evaluation": EvaluationItem,
    "wallet_links": WalletLink,
    "diverse_wallets": DiversityItem,
    "metric_definitions": MetricDefinitionItem,
}


class Data(Strict):
    kind: Literal[
        "multi_view_wallets",
        "metric_nearest_wallets",
        "max_diverse_wallets",
        "wallet_profile",
        "wallet_watchlist",
        "wallet_rank",
        "wallet_period_comparison",
        "similar_wallets",
        "similar_wallet_ranking",
        "wallet_evaluation",
        "wallet_links",
        "diverse_wallets",
        "metric_definitions",
    ]
    items: list[dict] = Field(max_length=100)
    target: Metrics | None = None

    @model_validator(mode="after")
    def typed_items(self):
        for item in self.items:
            ITEM_TYPES[self.kind].model_validate(item)
        return self


class RagDiagnostics(Strict):
    policy_version: Literal["style-hybrid-v1", "metrics4-filter-v1"]
    candidate_budget: int = Field(ge=5, le=100)
    query_count: Literal[2]
    vector_candidates: int = Field(ge=0)
    keyword_candidates: int = Field(ge=0)
    fused_candidates: int = Field(ge=0)
    filtered_candidates: int = Field(ge=0)
    returned_count: int = Field(ge=0, le=5)


class DiversityDiagnostics(Strict):
    policy_version: Literal["diversity-mmr-v1"]
    explanation_policy: Literal["win-pnl-first-two-sentences-v1"] | None = None
    pool_count: int = Field(ge=0, le=20)
    available_count: int = Field(ge=0, le=20)
    returned_count: int = Field(ge=0, le=5)
    model_config = {"extra": "forbid", "populate_by_name": True}
    lambda_: str = Field(alias="lambda", serialization_alias="lambda")
    min_distance: str
    style_axes: list[int]
    mean_pair_distance: str | None


class Meta(Strict):
    answer_policy: Literal["profile-four-metrics-three-sentences-v1", "watchlist-four-metrics-v1", "filtered-watchlist-four-metrics-v1"] | None = None
    chain: Literal["solana"] = "solana"
    batch_id: str | None = None
    as_of: str | None = None
    window_days: int | None = None
    currency: Literal["SOL"] = "SOL"
    roi_basis: Literal["window_gross_buy_capital"] = "window_gross_buy_capital"
    metric_version: str | None = None
    feature_version: str | None = None
    trace_id: str | None = None
    returned_count: int = 0
    requested_count: int = 0
    per_metric_limit: int | None = None
    stale: bool = False
    parameter_sources: dict[str, str] = Field(default_factory=dict)
    data_source: str | None = None
    is_mock: bool = False
    rag_mode: Literal["baseline", "optimized"] | None = None
    similarity_basis: Literal["pnl_roi_win_rate_trade_count"] | None = None
    similarity_version: Literal["performance4-log-z-cosine-v1"] | None = None
    rag_diagnostics: RagDiagnostics | None = None
    source_request_id: str | None = None
    candidate_pool_count: int | None = Field(default=None, ge=0, le=20)
    diversity_diagnostics: DiversityDiagnostics | None = None
    comparison_diagnostics: dict | None = None


class ErrorDetails(Strict):
    type: str
    retryable: bool
    retry_after_seconds: int | None = None


class Claim(Strict):
    text: str
    evidence_ids: list[str] = Field(min_length=1)


class ProfileClaim(Claim):
    category: Literal["performance", "activity", "caution"]


class Analysis(Strict):
    verdict: Literal["positive_with_risks", "mixed", "negative", "undetermined"]
    summary: str
    strengths: list[Claim]
    risks: list[Claim]
    summary_points: list[ProfileClaim] = Field(max_length=3)
    evidence_ids: list[str]
    limitations: list[str]


class ChatResponse(Strict):
    request_id: str | None
    session_id: str | None
    status: Literal["ok", "partial", "no_data", "unknown", "needs_clarification", "error"]
    code: str
    message: str
    intent: Literal["rank_query", "similar_wallet", "wallet_evaluate", "metric_explain", "unknown"] | None
    scenario: str | None
    data: Data | None
    analysis: Analysis | None
    meta: Meta
    error: ErrorDetails | None
    disclaimer: Literal["内容不构成任何投资建议。", "This information is not investment advice."] = DISCLAIMER


def envelope(request=None, **updates):
    result = {
        "request_id": str(request.request_id) if request else None,
        "session_id": str(request.session_id) if request else None,
        "status": "ok",
        "code": "OK",
        "message": "",
        "intent": None,
        "scenario": None,
        "data": None,
        "analysis": None,
        "meta": Meta().model_dump(),
        "error": None,
        "disclaimer": DISCLAIMER,
    }
    result.update(updates)
    return result


def error_response(error, request=None):
    status = (
        "needs_clarification"
        if error.code == "NEEDS_CLARIFICATION"
        else "no_data"
        if error.code in {"NO_DATA", "VECTOR_NOT_FOUND"}
        else "error"
    )
    return envelope(
        request,
        status=status,
        code=error.code,
        message=error.safe_message,
        error={"type": error.code, "retryable": error.retryable, "retry_after_seconds": error.retry_after},
    )


def map_row(row):
    return {
        "wallet_address": row["wallet_address"],
        "explorer_url": "https://explorer.solana.com/address/" + row["wallet_address"],
        "pnl_sol": row["pnl_sol"],
        "roi": row["roi_text"],
        "win_rate": row["win_rate_text"],
        "trade_count": row["trade_count"],
        "evidence_id": row["evidence_id"],
    }


def render_data(scope, rows, target_rows=()):
    scenario = scope.scenario
    if scenario == "wallet_links":
        return {
            "kind": "wallet_links",
            "items": [
                {
                    "wallet_address": scope.wallet_address,
                    "explorer_url": "https://explorer.solana.com/address/" + scope.wallet_address,
                }
            ],
        }
    if scenario == "wallet_period_compare":
        items = []
        for window in [30, 180]:
            row = next((r for r in rows if r["window_days"] == window), None)
            item = {
                "wallet_address": scope.wallet_address,
                "explorer_url": "https://explorer.solana.com/address/" + scope.wallet_address,
                "window_days": window,
                "available": row is not None,
                "pnl_sol": None,
                "roi": None,
                "win_rate": None,
                "trade_count": None,
                "data_coverage": None,
                "missing_reasons": ["WINDOW_UNAVAILABLE"],
                "evidence_id": None,
            }
            if row:
                item.update({**map_row(row), "data_coverage": row["coverage_text"], "missing_reasons": []})
            items.append(item)
        return {"kind": "wallet_period_comparison", "items": items if rows else []}
    items = []
    for row in rows:
        item = map_row(row)
        if scenario == "similar_multi_view":
            item.update(rank=row["rank"], matched_views=row["matched_views"], view_matches=row["view_matches"])
        elif scenario == "similar_per_metric":
            item.update(rank=row["rank"], matched_metrics=row["matched_metrics"], metric_differences=row["metric_differences"])
        elif scenario == "max_diverse_wallets":
            item.update(rank=row["rank"], pnl_rank=row["pnl_rank"])
        elif scenario == "wallet_profile":
            pass  # Four metrics only; no sample counts, coverage or behavior features.
        elif scenario in {"diverse_watchlist", "filtered_watchlist"}:
            item.update(rank=row["rank"], reasons=row["reasons"], risk_codes=["HISTORICAL_NOT_PREDICTIVE"])
        elif scenario in {"top_wallets", "top_win_rate", "watchlist"}:
            item.update(
                rank=row["rank"],
                closed_trades=row["closed_trades"],
                token_count=row["token_count"],
                data_coverage=row["coverage_text"],
                reasons=row.get("reasons", []),
                risk_codes=["HISTORICAL_NOT_PREDICTIVE"],
            )
            if scenario == "top_win_rate":
                item["win_rate_percent"] = row["win_rate_percent_text"]
                if row["sample_claim_code"] == "SMALL_SAMPLE":
                    item["risk_codes"].append("SMALL_SAMPLE")
        elif scenario in {"similar_short", "similar_steady", "similar_long"}:
            item.update(
                rank=row["rank"],
                similarity=row["similarity"],
                cosine_distance=row["cosine_distance"],
            )
        elif scenario == "diverse_wallets":
            item.update(
                rank=row["rank"],
                pnl_rank=row["pnl_rank"],
                selection_score=row["selection_score"],
                style_description=row["style_description"],
                features=row["performance_items"],
                roi_percent=row["roi_percent_text"],
                win_rate_percent=row["win_rate_percent_text"],
            )
        elif scenario == "similar_rerank":
            item.update(rank=row["rank"], similarity=row["similarity"])
        else:
            item.update(
                closed_trades=row["closed_trades"],
                token_count=row["token_count"],
                data_coverage=row["coverage_text"],
                features=row["feature_items"],
            )
        items.append(item)
    kind = (
        "multi_view_wallets" if scenario == "similar_multi_view"
        else "metric_nearest_wallets" if scenario == "similar_per_metric"
        else "max_diverse_wallets" if scenario == "max_diverse_wallets"
        else
        "wallet_profile" if scenario == "wallet_profile"
        else "wallet_watchlist" if scenario in {"diverse_watchlist", "filtered_watchlist"}
        else "wallet_rank"
        if scenario in {"top_wallets", "top_win_rate", "watchlist", "diverse_watchlist"}
        else "similar_wallets"
        if scenario in {"similar_short", "similar_steady", "similar_long"}
        else "similar_wallet_ranking"
        if scenario == "similar_rerank"
        else "diverse_wallets"
        if scenario == "diverse_wallets"
        else "wallet_evaluation"
    )
    return {"kind": kind, "items": items, "target": map_row(target_rows[0]) if target_rows else None}
