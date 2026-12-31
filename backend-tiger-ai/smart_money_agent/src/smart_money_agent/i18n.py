"""Localize public text after evidence checks, before response validation and storage."""

import re

from smart_money_agent.analysis_i18n import english_analysis
from smart_money_agent.locales import Locale

DISCLAIMER_EN = "This information is not investment advice."
UNKNOWN_EN = (
    "I can rank Solana wallets, find wallets with similar trading performance, "
    "explain trading metrics, and build watchlists. Try asking about one of these topics."
)
GLOSSARY_EN = {
    "pnl": (
        "Realized profit and loss (PnL)",
        "Profit or loss realized during the selected period, in SOL, after accounting for costs and "
        "trading fees. Positive values indicate gains and negative values indicate losses. Unrealized "
        "gains and losses on open positions are excluded.",
    ),
    "win_rate": (
        "Win rate",
        "Winning closed trades divided by all winning and losing closed trades, usually expressed as "
        "a percentage. Break-even trades are excluded. Without qualifying trades the rate is undefined. "
        "A high win rate does not guarantee positive total PnL.",
    ),
    "roi": (
        "Return on investment (ROI)",
        "Realized PnL divided by the capital spent on qualifying purchases during the period, usually "
        "expressed as a percentage. ROI is undefined for zero capital. It is not annualized and excludes "
        "unrealized returns on open positions.",
    ),
    "trade_count": (
        "Trade count",
        "The number of valid buy and sell events in the period. Each buy and sell counts separately. "
        "This differs from counts of distinct tokens, winning trades, or closed trades.",
    ),
}

_STATUS = {
    "UNKNOWN_INTENT": UNKNOWN_EN,
    "NEEDS_CLARIFICATION": "Please specify the wallet, time period and number of results you want.",
    "NO_DATA": "No matching data is available.",
    "VECTOR_NOT_FOUND": "This wallet lacks a usable four-metric vector. Values are missing or the normalized vector is zero.",
    "FORBIDDEN": "This request is outside the permitted scope or contains an unsupported operation.",
    "UNAUTHORIZED": "The API key is missing or invalid.",
    "UNSUPPORTED_CHAIN": "Only Solana is supported. Please provide a Solana wallet address.",
    "INVALID_ARGUMENT": "Check the request fields, wallet address, and query parameters.",
    "PAYLOAD_TOO_LARGE": "The request body exceeds the size limit.",
    "RATE_LIMITED": "Too many requests. Please try again later.",
    "SESSION_BUSY": "This session or request is being processed. Please try again later.",
    "IDEMPOTENCY_CONFLICT": "This request ID was used with different content.",
    "QUERY_VERSION_CHANGED": "The query rules have changed. Please submit a new request.",
    "DATA_NOT_READY": "No verified data snapshot is available.",
    "DATA_STALE": "The data snapshot is out of date or has an invalid timestamp.",
    "MODEL_TIMEOUT": "The model timed out. Please try again.",
    "ROUTE_FAILED": "The question could not be classified. Please try again.",
    "LLM_INVALID_JSON": "The model returned an invalid response. Please try again.",
    "REQUEST_TIMEOUT": "The request timed out. Please try again.",
    "DB_UNAVAILABLE": "The database is temporarily unavailable. Please try again later.",
    "INTERNAL_ERROR": "The request could not be completed. Please try again later.",
    "PARTIAL_DATA": "Only one period has data, so the periods cannot be compared.",
}

# A single status may have multiple actionable messages. Keep the protocol codes unchanged.
_TEXT = {
    "已返回结果。": "Results returned.",
    "已返回经过SQL核验的结果。": "Results verified against the database.",
    "以下是本系统交易指标的含义。": "Here is how the trading metrics are defined.",
    "可点击链接查看该钱包的链上交易记录。": "Open the link to view this wallet's on-chain transactions.",
    "文字内容待人工审核。": "Text pending human review.",
    "已在Q6原Top20候选池及原30天批次内，按盈亏>0、胜率>70%、交易次数>=2筛选并排序。":
        "Filtered and ranked the original Q6 top 20 for the same 30-day period by positive PnL, a win rate above 70%, and at least 2 trades.",
    "已在当前有效快照的30天钱包中，按盈亏>0、胜率>70%、交易次数>=2筛选并按盈亏降序排列。":
        "Wallets with positive PnL, a win rate above 70%, and at least 2 trades in the current 30-day snapshot, ranked by descending PnL.",
    "Q6原Top20候选池中没有符合盈亏>0、胜率>70%、交易次数>=2的钱包。":
        "No wallet in the original Q6 top 20 met all three watchlist criteria.",
    "当前有效快照中，没有符合30天盈亏>0、胜率>70%、交易次数>=2条件的钱包。":
        "No wallet in the current 30-day snapshot met all three watchlist criteria.",
    "目标钱包在当前30天快照中没有可用指标记录。": "No metrics are available for this wallet in the current 30-day snapshot.",
    "最终响应未能持久化，请稍后重试同一请求。": "The response could not be saved. Retry the same request later.",
    "恢复次数已达上限，请提交新请求。": "The retry limit has been reached. Submit a new request.",
    "问题包含不一致的业务意图，请明确查询目的。": "Please clarify which query you want to run.",
    "指标含义解释无需钱包、时间窗或筛选参数，请直接询问指标含义。": "Ask for metric definitions without a wallet, period or filters.",
    "每项数量仅适用于逐指标最近邻查询。": "A per-metric limit applies only to per-metric nearest matches.",
    "请明确本次要查询的唯一钱包。": "Please specify a single wallet.",
    "明确参数与问题中的钱包不一致。": "The supplied wallet does not match the address in the question.",
    "请明确唯一统计窗口，或明确要求双窗口比较。": "Specify a single time period or ask to compare both periods.",
    "模型识别窗口与请求不一致。": "The detected time period conflicts with the request.",
    "统计窗口与明确参数不一致。": "The requested time period conflicts with the supplied parameter.",
    "短线相似查询固定30天。": "Short-term similarity uses a 30-day period.",
    "180天相似查询固定180天。": "Long-term similarity uses a 180-day period.",
    "该查询固定使用最近30天。": "This query uses the last 30 days.",
    "问题包含不一致的榜单数量。": "Specify one ranking size.",
    "请明确每项指标统一选取的钱包数量。": "Specify the same number of wallets for each metric.",
    "逐指标查询每项支持1至3个，请保持文字与参数一致。": "Request 1 to 3 wallets per metric and use matching parameters.",
    "模型识别数量与请求不一致。": "The detected result count conflicts with the request.",
    "结果数量与明确参数不一致。": "The requested result count conflicts with the supplied limit.",
    "结果数量超出范围。": "The requested number of results is out of range.",
    "相似查询最多返回5个。": "Similarity searches return at most 5 wallets.",
    "胜率榜查询钱包集合，请勿指定单个钱包地址。": "Omit the wallet address when requesting a win rate ranking.",
    "双角度查询固定30天、最多5个，不附加筛选条件。": "Two-view comparisons use 30 days, at most 5 wallets, and no extra filters.",
    "逐指标最近邻查询不附加筛选条件。": "Per-metric nearest matches do not support additional filters.",
    "候选范围固定为盈利Top20。": "The candidate pool is the top 20 wallets by PnL.",
    "请使用30天盈利Top20范围内最多5个代表，不附加钱包或筛选条件。": "Select up to 5 wallets from the top 20 by 30-day PnL without a wallet address or additional filters.",
    "观察清单查询30天钱包集合，最多返回10个，请勿指定单个钱包。": "Watchlists use 30 days and up to 10 wallets. Omit individual wallet addresses.",
    "观察清单固定要求盈亏>0、胜率>70%、交易次数>=2。": "Watchlists require positive PnL, a win rate above 70%, and at least 2 trades.",
    "观察清单要求胜率严格高于70%。": "The watchlist requires a win rate strictly above 70%.",
    "观察清单要求交易次数不少于2次。": "The watchlist requires at least 2 trades.",
    "观察清单要求已实现盈亏严格大于0。": "The watchlist requires realized PnL strictly above zero.",
    "观察清单使用30天且最多10个。": "Watchlists use a 30-day period and return up to 10 wallets.",
    "观察清单使用固定准入阈值。": "Watchlist thresholds are fixed.",
    "请提供或明确当前Solana钱包地址；自报指标尚未核验。": "Provide a Solana wallet address. Self-reported metrics have not been verified.",
    "请先在当前会话执行Q6，建立原Top20候选池。": "Run Q6 in this session first to establish the original top 20.",
    "恢复请求必须沿用原Q6批次。": "A resumed request must use the original Q6 snapshot.",
    "Q6的原Top20候选池为空，无法生成观察清单。": "The original Q6 pool is empty, so a watchlist cannot be generated.",
    "请明确要排序的短线或稳健查询结果。": "Specify which previous similarity results to rank.",
    "请先查找相似钱包，再对该结果排序。": "Find similar wallets before ranking the results.",
    "来源结果与指定风格或窗口不一致。": "The previous results do not match the requested criteria or period.",
    "上一轮相似查询没有候选可排序。": "The previous similarity query returned no wallets to rank.",
    "RAG模式已切换，请在当前模式重新执行Q4后再排序。": "Retrieval mode changed. Run Q4 again before ranking.",
    "排序必须沿用原相似结果的窗口。": "Ranking must use the original similarity search period.",
    "请先查找或明确要排序的相似钱包结果。": "First find or specify the similar wallets to rank.",
    "相似查询计算版本已更新，请先重新查找相似钱包。": "Similarity rules changed. Repeat the similarity search first.",
    "请先在当前会话完成Q6差异化钱包查询。": "Run Q6 in this session first.",
    "该Q6没有保留完整候选池，请重新执行Q6。": "The previous candidate set is incomplete. Run Q6 again.",
    "原候选证据不再完整，不能扩大或替换候选。": "The original evidence is incomplete. The candidate set cannot be expanded or replaced.",
}


def _english_item(item):
    if item.get("code") in GLOSSARY_EN:
        name, meaning = GLOSSARY_EN[item["code"]]
        return {**item, "name": name, "meaning": meaning}
    if "style_description" in item:
        text = item["style_description"]
        if text == "交易表现说明待人工审核":
            text = "Performance description pending human review"
        else:
            text = (text.replace("PnL为", "PnL ").replace("，ROI为", ", ROI ")
                    .replace("，胜率为", ", win rate ").replace("，交易次数为", ", trade count ")
                    .replace("暂无数据", "unavailable").removesuffix("次"))
        return {**item, "style_description": text}
    return item


def localized(body: dict, locale: Locale) -> dict:
    """Preserve the SQL values, evidence identifiers and unverified demo replies."""
    if locale == "zh":
        return body
    result = {**body, "disclaimer": DISCLAIMER_EN}
    message = body["message"]
    if body.get("status") == "partial" and body.get("code") != "PARTIAL_DATA":
        result["message"] = "The explanation is unavailable. Only verified data is shown."
    elif match := re.fullmatch(r"每项(\d+)个，合并去重上限为(\d+)个，请保持数量一致。", message):
        result["message"] = f"With {match[1]} per metric, the combined limit is {match[2]} wallets."
    else:
        result["message"] = _TEXT.get(message, _STATUS.get(body["code"], message))
    if data := body.get("data"):
        if data["kind"] in {"metric_definitions", "diverse_wallets"}:
            result["data"] = {**data, "items": [_english_item(i) for i in data["items"]]}
    if analysis := body.get("analysis"):
        result["analysis"] = english_analysis(analysis, body.get("scenario"))
    return result
