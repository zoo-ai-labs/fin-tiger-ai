"""English rendering of verified analysis. No model calls, ranking or metric arithmetic."""

import re
from string import Formatter

from smart_money_agent.facts import RULES
from smart_money_agent.rag import CLAUSES


# Match the same registered templates used by the evidence validators. Captures are
# display strings, including the sign and trailing zeros supplied by PostgreSQL.
_FACTS = {
    "PERIOD_COMPARISON": (
        "Realized PnL was {short_pnl_text} SOL over 30 days and {long_pnl_text} SOL over 180 days, "
        "a difference of {period_pnl_delta_text} SOL (30 days minus 180 days). "
        "These periods have different lengths, so they cannot establish the consistency of returns."
    ),
    "PNL_POSITIVE": "Realized PnL over {window_text} days was positive at {pnl_display_text} SOL.",
    "PNL_NEGATIVE": "Realized PnL over {window_text} days was negative at {pnl_display_text} SOL.",
    "PNL_BREAKEVEN": "Realized PnL over {window_text} days was {pnl_display_text} SOL.",
    "ROI_AVAILABLE": (
        "ROI over {window_text} days was {roi_percent_text}%, based on the total capital used "
        "for purchases during that period."
    ),
    "ROI_UNAVAILABLE": "ROI is unavailable because the capital invested during this period is unknown.",
    "ACTIVITY_RECORDED": (
        "Over {window_text} days, the wallet recorded {trade_count_text} valid trades "
        "across {token_count_text} tokens."
    ),
    "NO_ACTIVITY": "No valid trades were recorded during this period, so sustained activity cannot be assessed.",
    "SMALL_SAMPLE": "The sample of closed trades with nonzero PnL is small ({closed_trades_text}).",
    "SAMPLE_AVAILABLE": (
        "The win rate was {win_rate_percent_text}% across {closed_trades_text} closed trades with nonzero PnL."
    ),
    "HISTORY_ONLY": "Past performance does not predict future returns. Consider data coverage and sample size.",
}

_CLAIMS = {
    "PNL_CLOSE": (
        "across the target and matching wallets, realized PnL differs by at most the greater "
        "of 1 SOL and 30% of the largest absolute PnL"
    ),
    "ROI_CLOSE": "ROI across the target and matching wallets differs by at most 10 percentage points",
    "WIN_RATE_CLOSE": "win rates across the target and matching wallets differ by at most 10 percentage points",
    "TRADE_COUNT_CLOSE": (
        "across the target and matching wallets, the highest trade count is at most 1.3 times the lowest"
    ),
    "FREQUENCY_CLOSE": "the highest daily trading frequency is at most 1.3 times the lowest among the matches",
    "HOLDING_CLOSE": "the longest median holding time is at most 1.3 times the shortest among the matches",
    "ACTIVE_COMMON": "all matching wallets traded on at least half the days in the period",
    "DRAWDOWN_BOUNDED": (
        "realized drawdown was at most 20% of invested capital for each match, "
        "which does not imply low future risk"
    ),
    "VOLATILITY_BOUNDED": (
        "the standard deviation of daily PnL was at most 10% of the capital invested "
        "during the period for each match"
    ),
    "GROUP_INSUFFICIENT": (
        "there are too few matches or too little evidence across the four metrics to establish "
        "a shared performance pattern or trading style"
    ),
    "WINNER_PROFIT": (
        "the top wallet led the group with realized gains of {value} SOL in the original period, "
        "which does not establish what caused those gains"
    ),
    "WINNER_LOSS": (
        "the top wallet's realized PnL in the original period was {value} SOL, the smallest loss in the group"
    ),
    "WINNER_BREAKEVEN": "the top wallet broke even in the original period with realized PnL of {value} SOL",
    "WINNER_ROI": "the wallet's ROI was {value}%, although ranking by profit does not measure capital efficiency",
    "WINNER_SAMPLE": (
        "the wallet recorded {value} closed trades with nonzero PnL, "
        "and past performance does not predict future returns"
    ),
    "WINNER_WIN_RATE": (
        "the wallet won {value}% of closed trades with nonzero PnL, "
        "which alone does not explain profitability"
    ),
}

# These messages originate in profile.sql, the comparison queries and their guards.
_MESSAGES = {
    "最近{days}天，该钱包已实现盈亏为{pnl} SOL，ROI为{roi}%": "Over the last {days} days, this wallet's realized PnL was {pnl} SOL and its ROI was {roi}%",
    "最近{days}天，该钱包已实现盈亏为{pnl} SOL，ROI暂无可用数据": "Over the last {days} days, this wallet's realized PnL was {pnl} SOL and its ROI was unavailable",
    "该钱包胜率为{rate}%，有效交易次数为{count}次": "The wallet had a win rate of {rate}% and recorded {count} valid trades",
    "该钱包胜率暂无可用数据，有效交易次数为{count}次": "The wallet's win rate was unavailable and it recorded {count} valid trades",
    "ROI和胜率缺失，无法完整判断该钱包的交易表现，且历史表现不代表未来收益": "Missing ROI and win rate data limit the assessment, and past performance does not predict future returns",
    "ROI缺失，无法判断投资回报率，且历史表现不代表未来收益": "ROI cannot be assessed because data is missing, and past performance does not predict future returns",
    "胜率缺失，无法判断交易胜率，且历史表现不代表未来收益": "The win rate cannot be assessed because data is missing, and past performance does not predict future returns",
    "这四项指标仅反映历史交易表现，不能据此判断未来收益或交易风格": "These four metrics describe historical performance only and cannot establish future returns or trading style",
    "分别按PnL与ROI、胜率与交易次数两个角度检索并合并去重，匹配角度见下表，单个角度接近不代表整体表现一致": "The table shows each wallet once and identifies which pair of metrics matched "
    "(PnL and ROI or win rate and trade count), although a match on one pair does not imply similar overall performance",
    "按PnL、ROI、胜率、交易次数分别选取绝对差最小的前{limit}个钱包并合并去重，单项接近不代表整体最相似": "The results combine the {limit} nearest matches by absolute difference for each metric "
    "(PnL, ROI, win rate and trade count) without duplicates, "
    "although a match on one metric does not imply the closest overall match",
    "从固定30天PnL前20候选中，按四项指标标准化后的余弦距离选择最大差异组合，历史指标差异不代表未来收益或风险分散": "The group with the greatest differences was selected from the top 20 wallets by 30-day PnL "
    "using cosine distance across four standardized metrics, "
    "but historical differences do not imply future returns or risk diversification",
    "仅依据当前候选和历史指标，不解释未经验证的盈利原因，也不预测未来收益。": "This analysis uses only the selected wallets and historical metrics. "
    "It does not establish the causes of profits or predict future returns.",
    "仅比较同批次30天Top20中所选钱包的PnL、ROI、胜率和交易次数；历史表现差异不代表未来收益或风险分散保证。": "This comparison covers only PnL, ROI, win rate and trade count for wallets selected from "
    "the same 30-day top 20 snapshot. Historical differences do not guarantee returns or diversification.",
}


def _pattern(template: str) -> re.Pattern:
    return re.compile(
        "".join(
            re.escape(literal) + (rf"(?P<{field}>-?[0-9]+(?:\.[0-9]+)?)" if field else "")
            for literal, field, _, _ in Formatter().parse(template)
        )
    )


_TRANSLATIONS = [
    *[(_pattern(RULES[key][2]), text) for key, text in _FACTS.items()],
    *[(_pattern(CLAUSES[key]), text) for key, text in _CLAIMS.items()],
    *[(_pattern(zh), text) for zh, text in _MESSAGES.items()],
]


def _render(text: str) -> str:
    for pattern, template in _TRANSLATIONS:
        if match := pattern.fullmatch(text):
            values = match.groupdict()
            for field, plural, singular in (
                ("count", "valid trades", "valid trade"),
                ("trade_count_text", "valid trades", "valid trade"),
                ("token_count_text", "tokens", "token"),
                ("closed_trades_text", "closed trades", "closed trade"),
                ("value", "closed trades", "closed trade"),
                ("limit", "nearest matches", "nearest match"),
            ):
                if values.get(field) == "1":
                    template = template.replace(plural, singular)
            return template.format_map(values)
    return text


_LEADERS = re.compile(
    r"(钱包[1-5](?:、钱包[1-5]){0,4})的(胜率|PnL|ROI|交易次数)(并列)?"
    r"(?:(?:在可用数据中最高（有([1-4])个钱包缺失）)|最高|最多)(（仍为亏损）|（盈亏平衡）)?"
)
_METRICS = {"胜率": "win rate", "PnL": "PnL", "ROI": "ROI", "交易次数": "trade count"}


def _leader(clause: str) -> str | None:
    """Preserve the leaders and caveats chosen by diverse.sql, including ties."""
    for name, metric in _METRICS.items():
        if clause == f"{name}均相同":
            return f"all wallets had the same {metric}"
        if clause == f"{name}暂无可用数据，无法比较{name}高低":
            return f"no {metric} data was available for comparison"
    match = _LEADERS.fullmatch(clause)
    if not match:
        return None
    names, name, tied, missing, qualifier = match.groups()
    wallets = names.replace("钱包", "Wallet ").split("、")
    if bool(tied) != (len(wallets) > 1):
        return None
    subject = " and ".join([", ".join(wallets[:-1]), wallets[-1]]) if tied else wallets[0]
    result = f"{subject} {'tied for' if tied else 'had'} the highest {_METRICS[name]}"
    if missing:
        unit = "wallet" if missing == "1" else "wallets"
        result += f" among wallets with data ({missing} {unit} missing)"
    return result + {None: "", "（仍为亏损）": " (still a loss)", "（盈亏平衡）": " (break-even)"}[qualifier]


def _diversity(text: str) -> str:
    if (
        text
        == "本次仅找到一个可用代表钱包，无法比较多个钱包的胜率和PnL。下表列出其PnL、ROI、胜率和交易次数，缺失项不作推断。"
    ):
        return (
            "Only one representative wallet was available, so its win rate and PnL cannot be compared. "
            "The table lists its PnL, ROI, win rate and trade count without inferring missing values."
        )
    if not text.startswith("所选钱包中，") or not text.endswith("。"):
        return text
    first, _, second = text.removesuffix("。").partition("。")
    equal = "，未发现这四项指标上的差异"
    clauses = first.removeprefix("所选钱包中，").rsplit("，", 1) + second.removesuffix(equal).rsplit("，", 1)
    results = [_leader(clause) for clause in clauses]
    if len(results) != 4 or not all(results):
        return text
    win, pnl, roi, trades = results
    suffix = ", so all four metrics were identical" if second.endswith(equal) else ""
    return f"Among the selected wallets, {win}, and {pnl}. {roi[0].upper() + roi[1:]}, and {trades}{suffix}."


def _summary(text: str, scenario: str | None) -> str:
    if scenario == "diverse_wallets":
        return _diversity(text)
    if scenario in {"performance", "wallet_period_compare"}:
        return " ".join(_render(fact) for fact in re.split(r"(?<=。) ", text))
    if not text.endswith("。"):
        return text
    delimiter = "。" if scenario == "wallet_profile" else "；"
    parts = text[:-1].split(delimiter)
    translated = [_render(part) for part in parts]
    if any(source == target for source, target in zip(parts, translated)):
        return text
    result = (". " if scenario == "wallet_profile" else ", and ").join(translated)
    return result[:1].upper() + result[1:] + "."


def english_analysis(analysis: dict, scenario: str | None) -> dict:
    """Render the public response without mutating the verified or cached analysis."""
    result = dict(analysis)
    result["summary"] = _summary(analysis["summary"], scenario)
    for key in ("summary_points", "strengths", "risks"):
        if key in analysis:
            result[key] = [{**point, "text": _render(point["text"])} for point in analysis[key]]
    if "limitations" in analysis:
        result["limitations"] = [_render(text) for text in analysis["limitations"]]
    return result
