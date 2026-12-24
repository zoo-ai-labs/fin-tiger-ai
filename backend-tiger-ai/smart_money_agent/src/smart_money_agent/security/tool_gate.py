"""阶段2/4：SQL 执行前的硬授权；模型输出不能扩大服务端已绑定的 Scope。"""

from dataclasses import dataclass, field
import json
import logging
from typing import Any
from smart_money_agent.errors import Forbidden
from smart_money_agent.models import ToolProposal

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Scope:
    principal_id: str
    session_id: str
    request_id: str
    intent: str
    scenario: str
    batch_id: str | None
    window_days: int | None
    wallet_address: str | None = None
    limit: int = 5
    candidate_ids: tuple[str, ...] = ()
    candidate_set_ref: str | None = None
    target_wallet: str | None = None
    parameter_sources: dict[str, str] = field(default_factory=dict)
    filters: dict = field(default_factory=dict)
    per_metric_limit: int = 1


class ToolGate:
    REGISTRY = {
        "top_wallets": "rank_wallets",
        "top_win_rate": "rank_wallets_by_win_rate",
        "wallet_period_compare": "compare_wallet_periods",
        "watchlist": "watchlist",
        "filtered_watchlist": "filtered_watchlist",
        "diverse_watchlist": "watchlist_from_diverse",
        "similar_short": "similar_wallets",
        "similar_steady": "similar_wallets",
        "similar_long": "similar_wallets",
        "diverse_wallets": "diverse_wallets",
        "similar_multi_view": "multi_view_wallets",
        "similar_per_metric": "metric_nearest_wallets",
        "max_diverse_wallets": "max_diverse_wallets",
        "similar_rerank": "rerank_existing",
        "performance": "wallet_evaluate",
        "wallet_profile": "wallet_evaluate",
    }

    def authorize(self, proposal: ToolProposal, scope: Scope):
        # 依次核对分支/批次、工具白名单、完整参数和 Q5 来源；全部通过后才允许查库。
        expected = self.REGISTRY.get(scope.scenario)
        expected_intent = (
            "similar_wallet"
            if scope.scenario.startswith("similar_") or scope.scenario in {"diverse_wallets", "max_diverse_wallets"}
            else "wallet_evaluate"
            if scope.scenario in {"performance", "wallet_profile"}
            else "rank_query"
        )
        if scope.intent != expected_intent or not scope.batch_id:
            raise Forbidden("QUERY_SCOPE_INVALID")
        if expected is None or proposal.action != "call" or proposal.tool_id != expected:
            raise Forbidden("TOOL_NOT_ALLOWED")
        if scope.scenario in {"similar_multi_view", "similar_per_metric", "max_diverse_wallets"}:
            expected_limit = 12 if scope.scenario == "similar_per_metric" else 5
            if (scope.window_days != 30 or scope.filters or scope.candidate_ids or scope.candidate_set_ref
                    or not 1 <= scope.limit <= expected_limit
                    or (scope.scenario == "max_diverse_wallets" and scope.wallet_address)
                    or (scope.scenario != "max_diverse_wallets" and not scope.wallet_address)):
                raise Forbidden("COMPARISON_SCOPE_INVALID")
            if scope.scenario == "similar_per_metric" and (
                type(scope.per_metric_limit) is not int or not 1 <= scope.per_metric_limit <= 3
                or scope.limit != 4 * scope.per_metric_limit
            ):
                raise Forbidden("PER_METRIC_SCOPE_INVALID")
        # The model may select a capability, not rewrite any server-approved query parameter.
        allowed = self.public_args(scope)
        if json.dumps(proposal.args, sort_keys=True) != json.dumps(allowed, sort_keys=True):
            raise Forbidden("ARGUMENT_SCOPE_MISMATCH")
        if scope.scenario == "similar_rerank" and (
            not scope.candidate_set_ref or len(scope.candidate_ids) > 5
        ):
            raise Forbidden("CANDIDATE_SCOPE_MISMATCH")
        if scope.scenario == "diverse_watchlist" and (
            not scope.candidate_set_ref
            or not 0 < len(scope.candidate_ids) <= 20
            or len(set(scope.candidate_ids)) != len(scope.candidate_ids)
            or scope.window_days != 30
            or not 1 <= scope.limit <= 10
            or scope.wallet_address is not None
            or scope.filters != {"min_pnl": "0", "min_win_rate": "0.70", "min_trades": 2}
        ):
            raise Forbidden("SOURCE_POOL_SCOPE_INVALID")
        if scope.scenario == "filtered_watchlist" and (
            scope.window_days != 30 or not 1 <= scope.limit <= 10
            or scope.wallet_address is not None or scope.candidate_ids or scope.candidate_set_ref
            or scope.filters != {"min_pnl": "0", "min_win_rate": "0.70", "min_trades": 2}
        ):
            raise Forbidden("FILTERED_WATCHLIST_SCOPE_INVALID")
        logger.info(
            "tool_authorized request_id=%s scenario=%s tool=%s batch_id=%s",
            scope.request_id,
            scope.scenario,
            expected,
            scope.batch_id,
        )
        return expected

    @staticmethod
    def public_args(scope):
        args: dict[str, Any] = {"window_days": scope.window_days, "limit": scope.limit}
        if scope.wallet_address:
            args["wallet_address"] = scope.wallet_address
        if scope.scenario == "similar_per_metric":
            args["per_metric_limit"] = scope.per_metric_limit
        args.update(scope.filters)
        return args
