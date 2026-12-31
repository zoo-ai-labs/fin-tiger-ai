"""阶段1/6：模型只分类；本模块校验参数并绑定不可扩大的查询 Scope。"""

import logging
import re
from decimal import Decimal
from dataclasses import replace
from smart_money_agent.models import BusinessRoute, validate_address
from smart_money_agent.llm.routing import JevRouter
from smart_money_agent.security.tool_gate import Scope
from smart_money_agent.errors import AgentError
from smart_money_agent.metric_definitions import is_definition_question, mentioned_metrics

logger = logging.getLogger(__name__)

UNKNOWN = (
    "我目前支持查询 Solana聪明钱钱包收益、查找交易表现相似钱包、"
    "解读钱包交易指标、筛选观察者清单，你可以换一个相关问题向我提问。"
)

# These patterns are used only for the server's independent scope checks. The
# classifier receives the verbatim request and wallet tokens are never rewritten.
WALLET_COUNT = re.compile(
    r"(?<![A-Za-z0-9])(\d+)(?:\s*个|(?:\s+(?:most|similar|closest|nearest|diverse|distinct|representative|"
    r"solana|profitable|unique)){0,3}\s+wallets?\b)", re.I
)
EACH_METRIC = re.compile(
    r"分别|每个指标|各项指标|\b(?:each|per|every|individual) (?:of (?:the )?(?:four |4 )?)?metrics?\b", re.I
)
DEDUPLICATE = re.compile(r"合并.*去重|去重.*合并|\b(?:de-?duplicat\w*|remove duplicates|dedup)\b", re.I)


def normalize(text):
    for a, b in [("一百八十", "180"), ("三十", "30"), ("三点", "3点"), ("五个", "5个"), ("十个", "10个")]:
        text = text.replace(a, b)
    text = re.sub(r"\b(?:one|a|last|past) month\b", "30 days", text, flags=re.I)
    return re.sub(r"\b(?:six|6) months\b", "180 days", text, flags=re.I)


def _windows(text):
    return {int(w) for w in re.findall(
        r"(?<![A-Za-z0-9])(\d+)\s*(?:天|(?:-?days?|d)(?![A-Za-z0-9]))", text, re.I
    )}


def _per_metric_counts(text):
    patterns = (
        r"(?:最接近|最近)(?:的)?\s*(\d+)\s*个",
        r"\b(\d+)\s+(?:closest|nearest|most similar|wallets? (?:closest|nearest)|per metric)\b",
        r"\b(?:closest|nearest|most similar)\s+(\d+)\b",
    )
    return {int(n) for pattern in patterns for n in re.findall(pattern, text, re.I)}


def _check_watchlist_thresholds(text):
    """Check literal filters too, even if Jev returned only the scenario."""
    operator = (
        r"高于|大于|超过|不低于|至少|低于|小于|不高于|至多|不少于|少于|等于|不超过|"
        r"above|over|greater than|higher than|more than|at least|no less than|"
        r"below|under|less than|lower than|at most|no more than|equal to|"
        r"<=|≤|>=|≥|>|<|="
    )
    greater = {"高于", "大于", "超过", ">", "above", "over", "greater than", "higher than", "more than"}
    at_least = {"不少于", "至少", ">=", "≥", "at least", "no less than"}
    # "at least 2 trades" and "trade count >= 2" express the same predicate.
    normalized = re.sub(
        rf"({operator})\s*(\d+)\s+trades?\b", r"trades \1 \2", " ".join(text.lower().split())
    )
    for key, suffix, accepted, expected, error in (
        (r"胜率|\bwin[ -]?rate\b", r"(?:%|percent\b)", greater, 70, "观察清单要求胜率严格高于70%。"),
        (r"交易(?:次数)?|\b(?:trade count|trades)\b", "", at_least, 2, "观察清单要求交易次数不少于2次。"),
        (r"盈亏|\bp[n&]l\b|\brealized profit\b", "", greater, 0, "观察清单要求已实现盈亏严格大于0。"),
    ):
        pattern = rf"(?:{key})\s*(?:is |of )?({operator})\s*(-?\d+(?:\.\d+)?)\s*{suffix}"
        for op, value in re.findall(pattern, normalized):
            if op not in accepted or Decimal(value) != expected:
                raise AgentError("NEEDS_CLARIFICATION", error, 200)


def _english_scenario(text):
    """Mirror the business capabilities for English free text, independently of UI locale."""
    text = text.lower()
    wallet = re.search(r"\bwallets?\b", text)
    win_rate = re.search(r"\bwin[ -]?rates?\b", text)
    if re.search(r"\bwatch[ -]?list\b", text) or (win_rate and re.search(r"\b(?:screen|filter)\b", text)):
        if re.search(r"\b(?:q6|(?:these|those|previous|original|above) (?:top )?20)\b", text):
            return "diverse_watchlist"
        return "filtered_watchlist"
    if not wallet and not re.search(r"\bsolana\b", text):
        return None
    if re.search(r"\btop\s*\d+", text):
        if re.search(
            r"\b(?:maximum|maximal|greatest|largest|biggest) (?:differences?|diversity)\b"
            r"|\bmost (?:different|diverse|dissimilar)\b", text
        ):
            return "max_diverse_wallets"
        if re.search(r"\b(?:diverse|diversity|distinct|representatives?|different)\b", text):
            return "diverse_wallets"
    if re.search(r"\b(?:similar|similarity|closest|nearest|close to|alike)\b", text):
        if re.search(r"\b(?:two|2|dual)[ -](?:angles?|views?|perspectives?|groups?)\b", text):
            return "similar_multi_view"
        if EACH_METRIC.search(text):
            return "similar_per_metric"
        if re.search(r"\b(?:previous|earlier|these|those|q[46])\b", text) and re.search(
            r"\b(?:sort|rank|re-?rank|reorder)\b", text
        ):
            return "similar_rerank"
        if re.search(r"\bsteady\b", text):
            return "similar_steady"
        long_window = 180 in _windows(text) or re.search(r"\blong[ -]term\b", text)
        return "similar_long" if long_window else "similar_short"
    if _windows(text) == {30, 180} and re.search(r"\b(?:compare|comparison|differences?|vs|versus)\b", text):
        return "wallet_period_compare"
    if re.search(r"\b(?:top\s*\d+|highest|best|most profitable|rank(?:ing)?|leaderboard)\b", text):
        if win_rate:
            return "top_win_rate"
        if re.search(r"\b(?:p[n&]l|profits?|profitable|earnings?|returns?)\b", text):
            return "top_wallets"
    if re.search(r"\b(?:3|three)[ -](?:sentences?|points?)\b", text):
        return "wallet_profile"
    if re.search(r"\b(?:transaction (?:details|history|records)|on-chain transactions)\b", text):
        return "wallet_links"
    if re.search(r"\b(?:evaluat\w*|assess\w*|perform(?:ance|ing|ed)?|summari[sz]e)\b", text):
        return "performance"
    return None


def scenario_for(text):
    text = normalize(text)
    # Multi-query comparisons must precede generic metric explanations/similarity.
    if re.search(r"差异最大|最大差异", text) and re.search(r"前\s*20|top\s*20", text, re.I):
        return "max_diverse_wallets"
    if "钱包" in text and re.search(r"两个角度|两个方面|双角度|双视角", text) and re.search(r"相近|接近|相似", text):
        return "similar_multi_view"
    if "钱包" in text and re.search(r"分别|每个指标|各项指标", text) and re.search(r"最接近|最近的|最近邻", text):
        return "similar_per_metric"
    if is_definition_question(text):
        return "metric_definitions"
    if "观察清单" in text or (re.search(r"挑|筛选", text) and "胜率" in text):
        if re.search(
            r"(?<![A-Za-z0-9])Q6(?![A-Za-z0-9])|这\s*20\s*个|上述\s*20|前面.*20", text, re.I
        ):
            return "diverse_watchlist"
        # Keep the old explicitly stated >60% / >=30 global policy as compatibility.
        if re.search(r"胜率.{0,8}60\s*%", text) and re.search(r"交易(?:次数)?.{0,8}30\s*次", text):
            return "watchlist"
        return "filtered_watchlist"
    if re.search(r"差异化|风格.{0,8}(?:差异|区别)|(?:差异|区别).{0,8}风格", text) and re.search(
        r"前\s*20(?!\d)|top\s*20(?!\d)", text, re.I
    ):
        return "diverse_wallets"
    if re.search(r"(刚才|这些|这5个|前面\s*Q4).*相似.*(盈利|排序|排一下|从高到低)", text, re.I):
        return "similar_rerank"
    if re.search(r"(相似|接近)", text) and re.search(r"(钱包|风格)", text):
        return (
            "similar_steady"
            if "稳健" in text
            else "similar_long"
            if re.search(r"长期|180", text)
            else "similar_short"
        )
    if "观察清单" in text or (re.search(r"挑|筛选", text) and "胜率" in text):
        return "watchlist"
    if (
        re.search(r"30\s*天", text)
        and re.search(r"180\s*天", text)
        and re.search(r"区别|对比|比较|差异", text)
    ):
        return "wallet_period_compare"
    if "胜率" in text and "钱包" in text and re.search(
        r"(?<![A-Za-z0-9])top\s*\d+(?!\d)|前\s*\d+|最高|排名|榜单|从高到低", text, re.I
    ):
        return "top_win_rate"
    if re.search(r"最赚钱|收益最好|收益最好的|榜单|排名|最盈利", text) or (
        "钱包" in text
        and re.search(r"盈亏|收益|盈利", text)
        and re.search(r"(?<![A-Za-z0-9])top\s*\d+(?!\d)|前\s*\d+\s*(?:个)?\s*钱包", text, re.I)
    ):
        return "top_wallets"
    if re.search(r"(?:3|三)\s*(?:点|句话)", text) and re.search(r"特点|概括|总结", text):
        return "wallet_profile"
    if re.search(r"表现|评价|好不好", text) or (
        "怎么样" in text and re.search(r"钱包|收益|交易|盈亏|胜率", text)
    ):
        return "performance"
    if re.search(r"交易详情|具体交易|交易记录|链上交易", text):
        return "wallet_links"
    return _english_scenario(text)


def reconcile_similarity_route(text, rule_scenario, route, explicit):
    """Canonicalize precise current tasks only within read-only similarity types.

    Jev must still select the same capability family. Current explicit 30/180-day
    text wins over a legacy subtype or a previous turn's window. Other intents,
    A complete four-metric TopK-and-dedup task additionally identifies Q9 with
    fixed 30 days. Other intents, ambiguous windows and parameter conflicts
    retain the normal fail-closed validation path. Limits are never changed here.
    """
    ordinary = {"similar_short", "similar_long", "similar_steady"}
    # Q9's explicit four independent TopK searches are a different query from
    # ordinary/multiview similarity. Resolve only this complete, unambiguous
    # current task, within the same read-only similarity capability family.
    windows = _windows(text)
    if (
        rule_scenario == "similar_per_metric"
        and route.intent == "similar_wallet"
        and route.scenario in ordinary | {"similar_multi_view", "similar_per_metric"}
        and set(mentioned_metrics(text)) == {"pnl", "roi", "win_rate", "trade_count"}
        and EACH_METRIC.search(text)
        and _per_metric_counts(text) & {1, 2, 3}
        and DEDUPLICATE.search(text)
        and windows in (set(), {30})
        and explicit.get("window_days") in {None, 30}
    ):
        # Count remains untouched: independent per-axis and merged limits are
        # parsed and checked after classification.
        return BusinessRoute.model_validate({**route.model_dump(), "scenario": "similar_per_metric", "window_days": 30})
    if rule_scenario not in ordinary or route.scenario not in ordinary or route.intent != "similar_wallet":
        return route
    if windows not in ({30}, {180}):
        return route
    window = windows.pop()
    if explicit.get("window_days") not in {None, window}:
        return route
    steady = re.search(r"稳健|\bsteady\b", text, re.I)
    canonical = "similar_short" if window == 30 else "similar_steady" if steady else "similar_long"
    if rule_scenario != canonical:
        return route
    return BusinessRoute.model_validate({**route.model_dump(), "scenario": canonical, "window_days": window})


class Router:
    def __init__(self, settings, model, repository, sessions):
        self.settings, self.model, self.repository, self.sessions = settings, model, repository, sessions
        self.classifier = JevRouter(settings, model)

    async def resolve(
        self, request, principal, conn, recent, deadline, recovered_batch=None, recovered_context=None
    ):
        logger.info("route_started request_id=%s", request.request_id)
        text = normalize(request.message)
        if request.chain != "solana" or re.search(
            r"0x[a-fA-F0-9]{40}|\b(?:ethereum|bitcoin|bsc|polygon)\b|以太坊|比特币", text, re.I
        ):
            raise AgentError("UNSUPPORTED_CHAIN", "当前仅支持Solana，请提供Solana钱包地址。", 400)
        explicit = request.parameters.model_dump(exclude_none=True)
        rule_scenario = scenario_for(text)
        # Navigation remains deterministic; all business questions use Jev, including Q1-Q13.
        route = None
        if rule_scenario == "wallet_links":
            scenario = rule_scenario
        else:
            route = await self.classifier.classify(request, recent, deadline)
            original_route = route
            route = reconcile_similarity_route(text, rule_scenario, route, explicit)
            if route != original_route:
                logger.info(
                    "route_similarity_reconciled request_id=%s model_scenario=%s model_window=%s "
                    "scenario=%s window_days=%s",
                    request.request_id, original_route.scenario, original_route.window_days,
                    route.scenario, route.window_days,
                )
            scenario = route.scenario
            if rule_scenario and scenario != rule_scenario:
                logger.info("route_intent_mismatch request_id=%s rule_scenario=%s model_scenario=%s",
                            request.request_id, rule_scenario, scenario)
                raise AgentError("NEEDS_CLARIFICATION", "问题包含不一致的业务意图，请明确查询目的。", 200)
        if scenario == "unknown":
            logger.info("route_unknown request_id=%s", request.request_id)
            return Scope(
                principal, str(request.session_id), str(request.request_id), "unknown", "unknown", None, None
            )
        if scenario == "metric_definitions":
            if explicit:
                raise AgentError("NEEDS_CLARIFICATION", "指标含义解释无需钱包、时间窗或筛选参数，请直接询问指标含义。", 200)
            return Scope(
                principal, str(request.session_id), str(request.request_id), "metric_explain",
                "metric_definitions", None, None, limit=len(mentioned_metrics(text)) or 4,
            )
        if "per_metric_limit" in explicit and scenario != "similar_per_metric":
            raise AgentError("NEEDS_CLARIFICATION", "每项数量仅适用于逐指标最近邻查询。", 200)
        intent = (
            "similar_wallet"
            if scenario.startswith("similar_") or scenario in {"diverse_wallets", "max_diverse_wallets"}
            else "wallet_evaluate"
            if scenario in {"performance", "wallet_profile"}
            else "rank_query"
        )
        if scenario == "wallet_links":
            intent = "unknown"
        address = explicit.get("wallet_address")
        # Require a full base58 token; never truncate/repair a cryptographic address.
        tokens = re.findall(r"(?<![A-Za-z0-9])[1-9A-HJ-NP-Za-km-z]{32,44}(?![A-Za-z0-9])", request.message)
        unique = list(dict.fromkeys(tokens))
        for token in unique:
            validate_address(token)
        if len(unique) > 1:
            raise AgentError("NEEDS_CLARIFICATION", "请明确本次要查询的唯一钱包。", 200)
        if address and unique and address != unique[0]:
            raise AgentError("NEEDS_CLARIFICATION", "明确参数与问题中的钱包不一致。", 200)
        if not address and unique:
            address = unique[0]
        if not address and re.search(r"这个|该钱包|这个钱包|\b(?:this|that|the same) wallet\b", text, re.I):
            address = next(
                (
                    r["context_summary"].get("wallet_ref")
                    for r in recent
                    if r["context_summary"].get("wallet_ref")
                ),
                None,
            )
        windows = _windows(text)
        if windows - {30, 180} or (len(windows) > 1 and scenario != "wallet_period_compare"):
            raise AgentError("NEEDS_CLARIFICATION", "请明确唯一统计窗口，或明确要求双窗口比较。", 200)
        window = explicit.get("window_days")
        # Model-extracted slots are subordinate to explicit parameters and literal user text.
        if route and route.window_days is not None:
            if (window is not None and route.window_days != window) or (
                windows and scenario != "wallet_period_compare" and windows != {route.window_days}
            ):
                raise AgentError("NEEDS_CLARIFICATION", "模型识别窗口与请求不一致。", 200)
            if window is None:
                window = route.window_days
        if window and windows and scenario != "wallet_period_compare" and windows != {window}:
            raise AgentError("NEEDS_CLARIFICATION", "统计窗口与明确参数不一致。", 200)
        if scenario == "wallet_period_compare":
            window = None
        elif scenario == "similar_short":
            if window not in {None, 30}:
                raise AgentError("NEEDS_CLARIFICATION", "短线相似查询固定30天。", 200)
            window = 30
        elif scenario in {"similar_steady", "similar_long"}:
            if window not in {None, 180}:
                raise AgentError("NEEDS_CLARIFICATION", "180天相似查询固定180天。", 200)
            window = 180
        elif scenario in {"diverse_wallets", "max_diverse_wallets", "similar_multi_view", "similar_per_metric", "diverse_watchlist", "filtered_watchlist"}:
            if window not in {None, 30} or (windows and windows != {30}):
                raise AgentError("NEEDS_CLARIFICATION", "该查询固定使用最近30天。", 200)
            window = 30
        elif window is None:
            window = (
                next(iter(windows))
                if len(windows) == 1
                else next(
                    (
                        r["context_summary"].get("window_days")
                        for r in recent
                        if r["context_summary"].get("window_days")
                    ),
                    30,
                )
            )
        limit = explicit.get("limit")
        question_count = WALLET_COUNT.search(text)
        if scenario in {"top_wallets", "top_win_rate"}:
            top_count = re.search(r"(?<![A-Za-z0-9])top\s*(\d+)(?!\d)", text, re.I)
            top_count = top_count or re.search(r"前\s*(\d+)\s*(?:个)?\s*钱包", text)
            if top_count:
                if any(n != top_count[1] for n in WALLET_COUNT.findall(text)):
                    raise AgentError("NEEDS_CLARIFICATION", "问题包含不一致的榜单数量。", 200)
                question_count = top_count
        if scenario in {"diverse_wallets", "max_diverse_wallets"}:
            # Top20 is the pool size, not the requested number of representatives.
            requested = [m for m in WALLET_COUNT.finditer(text) if int(m[1]) != 20]
            question_count = requested[-1] if requested else None
        per_metric_limit = 1
        if scenario == "similar_per_metric":
            stated = _per_metric_counts(text)
            if len(stated) > 1:
                raise AgentError("NEEDS_CLARIFICATION", "请明确每项指标统一选取的钱包数量。", 200)
            per_metric_limit = explicit.get("per_metric_limit", next(iter(stated), 3))
            if not 1 <= per_metric_limit <= 3 or (stated and stated != {per_metric_limit}):
                raise AgentError("NEEDS_CLARIFICATION", "逐指标查询每项支持1至3个，请保持文字与参数一致。", 200)
            merged_limit = per_metric_limit * 4
            caps = {int(n) for n in re.findall(
                r"(?:最多|至多|up to|at most)\s*(\d+)\s*(?:个|(?:unique )?wallets?\b)", text, re.I
            )}
            if (explicit.get("limit") not in {None, merged_limit}
                    or (caps and caps != {merged_limit})
                    or (route and route.limit not in {None, per_metric_limit, merged_limit})):
                raise AgentError("NEEDS_CLARIFICATION", f"每项{per_metric_limit}个，合并去重上限为{merged_limit}个，请保持数量一致。", 200)
            question_count = None
            limit = merged_limit
        if scenario in {"diverse_watchlist", "filtered_watchlist"}:
            # "这20个" is the source pool, whereas "最多10个" is the output limit.
            question_count = re.search(r"(?:最多|至多|给我|返回|列出|生成|选出|筛选|挑)\s*(\d+)\s*个", text)
            if not question_count and re.search(r"\bwallets?\b", text, re.I):
                question_count = next(
                    (m for m in WALLET_COUNT.finditer(text) if scenario != "diverse_watchlist" or int(m[1]) != 20),
                    None,
                )
        if (
            route
            and route.limit is not None
            and scenario not in {"similar_rerank", "similar_per_metric", "wallet_period_compare", "performance", "wallet_profile"}
        ):
            if (limit is not None and route.limit != limit) or (
                question_count and int(question_count[1]) != route.limit
            ):
                raise AgentError("NEEDS_CLARIFICATION", "模型识别数量与请求不一致。", 200)
            if limit is None:
                limit = route.limit
        if (
            question_count
            and limit is not None
            and scenario != "similar_rerank"
            and int(question_count[1]) != limit
        ):
            raise AgentError("NEEDS_CLARIFICATION", "结果数量与明确参数不一致。", 200)
        limit = limit or (
            int(question_count[1])
            if question_count
            else 10
            if scenario in {"watchlist", "diverse_watchlist", "filtered_watchlist"}
            else 3
            if scenario in {"diverse_wallets", "max_diverse_wallets", "similar_multi_view"}
            else 5
        )
        if not 1 <= limit <= 100:
            raise AgentError("INVALID_ARGUMENT", "结果数量超出范围。", 400)
        if scenario in {"similar_short", "similar_steady", "similar_long"} and limit > 5:
            raise AgentError("INVALID_ARGUMENT", "相似查询最多返回5个。", 400)
        if scenario == "top_win_rate" and address:
            raise AgentError("NEEDS_CLARIFICATION", "胜率榜查询钱包集合，请勿指定单个钱包地址。", 200)
        if scenario == "similar_multi_view" and (limit > 5 or explicit.keys() & {"min_pnl", "min_win_rate", "min_trades"}):
            raise AgentError("NEEDS_CLARIFICATION", "双角度查询固定30天、最多5个，不附加筛选条件。", 200)
        if scenario == "similar_per_metric" and explicit.keys() & {"min_pnl", "min_win_rate", "min_trades"}:
            raise AgentError("NEEDS_CLARIFICATION", "逐指标最近邻查询不附加筛选条件。", 200)
        if scenario in {"diverse_wallets", "max_diverse_wallets"}:
            pools = re.findall(r"(?:前\s*|top\s*)(\d+)", text, re.I)
            if pools and set(pools) != {"20"}:
                raise AgentError("NEEDS_CLARIFICATION", "候选范围固定为盈利Top20。", 200)
            if address or limit > 5 or explicit.keys() & {"min_pnl", "min_win_rate", "min_trades"}:
                raise AgentError(
                    "NEEDS_CLARIFICATION", "请使用30天盈利Top20范围内最多5个代表，不附加钱包或筛选条件。", 200
                )
        if scenario in {"diverse_watchlist", "filtered_watchlist"}:
            if address or window != 30 or limit > 10:
                raise AgentError("NEEDS_CLARIFICATION", "观察清单查询30天钱包集合，最多返回10个，请勿指定单个钱包。", 200)
            for key, value in {"min_pnl": "0", "min_win_rate": "0.70", "min_trades": 2}.items():
                if key in explicit and Decimal(str(explicit[key])) != Decimal(str(value)):
                    raise AgentError("NEEDS_CLARIFICATION", "观察清单固定要求盈亏>0、胜率>70%、交易次数>=2。", 200)
            _check_watchlist_thresholds(text)
        if scenario == "watchlist":
            if window != 30 or limit > 10:
                raise AgentError("NEEDS_CLARIFICATION", "观察清单使用30天且最多10个。", 200)
            for key, expected in [("min_pnl", "0"), ("min_win_rate", "0.60"), ("min_trades", 30)]:
                if key in explicit and str(explicit[key]) not in {
                    str(expected),
                    "0.6" if key == "min_win_rate" else str(expected),
                }:
                    raise AgentError("NEEDS_CLARIFICATION", "观察清单使用固定准入阈值。", 200)
        if (
            scenario
            in {
                "wallet_period_compare",
                "similar_short",
                "similar_steady",
                "similar_long",
                "similar_multi_view",
                "similar_per_metric",
                "performance",
                "wallet_profile",
                "wallet_links",
            }
            and not address
        ):
            raise AgentError("NEEDS_CLARIFICATION", "请提供或明确当前Solana钱包地址；自报指标尚未核验。", 200)
        scope = Scope(
            principal,
            str(request.session_id),
            str(request.request_id),
            intent,
            scenario,
            None,
            window,
            wallet_address=address,
            per_metric_limit=per_metric_limit,
            limit=2
            if scenario == "wallet_period_compare"
            else 1
            if scenario in {"performance", "wallet_profile", "wallet_links"}
            else limit,
            filters={k: explicit[k] for k in ["min_pnl", "min_win_rate", "min_trades"] if k in explicit},
            parameter_sources={k: "explicit" for k in explicit},
        )
        if scenario == "wallet_links":
            logger.info("route_navigation request_id=%s scenario=wallet_links", request.request_id)
            return scope
        if scenario == "filtered_watchlist":
            # Independent Q12 never restores a candidate set or batch from Q6.
            snapshot = await self.repository.snapshot(recovered_batch)
            return replace(
                scope, batch_id=str(snapshot["batch_id"]), window_days=30,
                filters={"min_pnl": "0", "min_win_rate": "0.70", "min_trades": 2},
                parameter_sources={**scope.parameter_sources, "window_days": "message" if windows else "default",
                                   "thresholds": "q12_global_gt70_gte2"},
            )
        if scenario == "diverse_watchlist":
            restored = (recovered_context or {}).get("source_request_id")
            source = next(
                (r for r in recent if r["context_summary"].get("scenario") == "diverse_wallets"), None
            )
            source_id = restored or (source["request_id"] if source else None)
            if not source_id:
                raise AgentError("NEEDS_CLARIFICATION", "请先在当前会话执行Q6，建立原Top20候选池。", 200)
            old, ids = await self.sessions.diversity_source(conn, principal, request.session_id, source_id)
            snapshot = await self.repository.snapshot(str(old["batch_id"]))
            if recovered_batch and str(recovered_batch) != str(snapshot["batch_id"]):
                raise AgentError("NEEDS_CLARIFICATION", "恢复请求必须沿用原Q6批次。", 200)
            actual = await self.repository.diversity_pool(str(snapshot["batch_id"]))
            if ids != actual:
                from smart_money_agent.errors import Forbidden

                raise Forbidden("SOURCE_POOL_MEMBERSHIP_INVALID")
            if not ids:
                raise AgentError("NO_DATA", "Q6的原Top20候选池为空，无法生成观察清单。", 200)
            return replace(
                scope,
                batch_id=str(snapshot["batch_id"]),
                window_days=30,
                candidate_ids=ids,
                candidate_set_ref=str(old["request_id"]),
                filters={"min_pnl": "0", "min_win_rate": "0.70", "min_trades": 2},
                parameter_sources={
                    **scope.parameter_sources,
                    "candidate_pool": "Q6_original_top20",
                    "thresholds": "q9_policy_gt70_gte2",
                },
            )
        if scenario == "similar_rerank":
            # Q5 的权限来源是上一轮持久化候选，不能从本轮模型回答重建或扩充。
            # ASCII token boundaries allow natural Chinese text such as “前面Q6返回”.
            short_source = bool(re.search(r"(?<![A-Za-z0-9])Q4(?![A-Za-z0-9])|短线", text, re.I))
            steady_source = bool(re.search(r"(?<![A-Za-z0-9])Q6(?![A-Za-z0-9])|长期|稳健", text, re.I))
            if short_source and steady_source:
                raise AgentError("NEEDS_CLARIFICATION", "请明确要排序的短线或稳健查询结果。", 200)
            source_scenarios = (
                {"similar_short"}
                if short_source
                else {"similar_steady"}
                if steady_source
                else {"similar_short", "similar_steady", "similar_long"}
            )
            source = next(
                (r for r in recent if r["context_summary"].get("scenario") in source_scenarios),
                None,
            )
            if not source:
                raise AgentError("NEEDS_CLARIFICATION", "请先查找相似钱包，再对该结果排序。", 200)
            old, summary, ids = await self.sessions.source(
                conn, principal, request.session_id, source["request_id"]
            )
            if (
                summary.get("scenario") not in source_scenarios
                or (short_source and summary.get("window_days") != 30)
                or (steady_source and summary.get("window_days") != 180)
            ):
                raise AgentError("NEEDS_CLARIFICATION", "来源结果与指定风格或窗口不一致。", 200)
            if not ids:
                raise AgentError("NO_DATA", "上一轮相似查询没有候选可排序。", 200)
            current_mode = getattr(self.settings, "rag_mode", None)
            if (
                current_mode
                and (old.get("response_payload", {}).get("meta") or {}).get("rag_mode") != current_mode
            ):
                raise AgentError(
                    "NEEDS_CLARIFICATION", "RAG模式已切换，请在当前模式重新执行Q4后再排序。", 200
                )
            if (explicit.get("window_days") and explicit["window_days"] != summary["window_days"]) or (
                windows and windows != {summary["window_days"]}
            ):
                raise AgentError("NEEDS_CLARIFICATION", "排序必须沿用原相似结果的窗口。", 200)
            snapshot = await self.repository.snapshot(str(old["batch_id"]))
            bound = replace(
                scope,
                batch_id=str(snapshot["batch_id"]),
                window_days=summary["window_days"],
                wallet_address=None,
                target_wallet=summary.get("target_wallet") or summary["wallet_ref"],
                candidate_ids=ids,
                candidate_set_ref=str(source["request_id"]),
                limit=len(ids),
            )
            logger.info(
                "route_scope_bound request_id=%s scenario=%s intent=%s batch_id=%s "
                "window_days=%s limit=%s candidate_count=%s source=previous_result",
                request.request_id,
                scenario,
                intent,
                bound.batch_id,
                bound.window_days,
                bound.limit,
                len(ids),
            )
            return bound
        # snapshot 在生产仓储中会查库并验证 published/时效；单元测试只返回内存编号。
        snapshot = await self.repository.snapshot(str(recovered_batch) if recovered_batch else None)
        bound = replace(scope, batch_id=str(snapshot["batch_id"]))
        if scenario == "diverse_wallets":
            bound = replace(bound, candidate_ids=await self.repository.diversity_pool(bound.batch_id))
        logger.info(
            "route_scope_bound request_id=%s scenario=%s intent=%s batch_id=%s window_days=%s limit=%s",
            request.request_id,
            scenario,
            intent,
            bound.batch_id,
            bound.window_days,
            bound.limit,
        )
        return bound
