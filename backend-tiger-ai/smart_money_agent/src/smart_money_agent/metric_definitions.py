"""Versioned project metric glossary; no model-generated definitions or market reads."""

import re

GLOSSARY_SOURCE = "project_metric_glossary_v1"
DEFINITIONS = (
    ("pnl", "PnL（已实现盈亏）",
     "本系统指统计窗口内已实现的盈利或亏损，按约定成本和交易费用口径计算，单位为SOL；正数表示盈利，负数表示亏损，不包含未平仓持仓的浮动盈亏。"),
    ("win_rate", "胜率",
     "盈利平仓数 ÷（盈利平仓数＋亏损平仓数），通常用百分比表示；零收益平仓不计入分母，没有有效平仓样本时无法计算。胜率高不一定意味着总盈亏为正。"),
    ("roi", "ROI（投资回报率）",
     "本系统为统计窗口内的已实现盈亏 ÷ 窗口有效买入本金，通常用百分比表示；本金为0时无法计算。它不是年化收益率，也不代表未平仓持仓的收益。"),
    ("trade_count", "交易次数",
     "统计窗口内有效买卖交易事件的数量，买入和卖出分别计数；它不等于交易币种数、盈利次数或已平仓交易数。"),
)
ALIASES = {
    "pnl": r"(?<![A-Za-z0-9_])p(?:n|&)l(?![A-Za-z0-9_])|\bprofit (?:and|or) loss\b|已实现盈亏|盈亏金额",
    "win_rate": r"胜率|\bwin[ -]?rates?\b",
    "roi": r"(?<![A-Za-z0-9_])roi(?![A-Za-z0-9_])|\breturn on investment\b|投资回报率",
    "trade_count": r"交易次数|交易笔数|交易数量|交易数|\b(?:trade counts?|number of trades|trades)\b",
}


def mentioned_metrics(text):
    positions = []
    for code, pattern in ALIASES.items():
        match = re.search(pattern, text, re.I)
        if match:
            positions.append((match.start(), code))
    return [code for _, code in sorted(positions)]


def is_definition_question(text):
    if not mentioned_metrics(text):
        return False
    if re.search(r"什么意思|含义|定义|计算公式|计算口径|(?:怎么|如何)计算", text, re.I):
        return True
    terms = "(?:" + "|".join(ALIASES.values()) + ")"
    if re.search(rf"(?:{terms}|指标)\s*(?:分别|各自)?\s*是什么|什么(?:是|叫)\s*{terms}", text, re.I):
        return True
    # Accept a bare request to explain named metrics, without swallowing wallet analysis.
    remaining = text
    for pattern in ALIASES.values():
        remaining = re.sub(pattern, "", remaining, flags=re.I)
    # Only accept standalone glossary prompts, e.g. "What is ROI?" but
    # not "What is the ROI of this wallet?" or a ranking mentioning PnL.
    if re.fullmatch(
        r"\s*(?:please\s+)?(?:define|explain|what(?:'s| is| are| do| does)|"
        r"how (?:is|are|do (?:you|we|i) calculate))\b"
        r"(?:[\s,?!.&/]|\b(?:the|a|an|and|or|meaning|definitions?|of|"
        r"these|four|trading|metrics?|realized|mean|stand for|calculated)\b)*",
        remaining,
        re.I,
    ):
        return True
    return bool(re.fullmatch(
        r"\s*(?:请)?(?:解释|介绍|说明)(?:一下)?[\s、，,和与及/]*"
        r"(?:这[四4]个(?:交易)?指标|这些(?:交易)?指标|等(?:交易)?指标)?[\s？?。！!]*",
        remaining,
    ))


def definition_data(text):
    requested = mentioned_metrics(text) or [row[0] for row in DEFINITIONS]
    catalog = {code: {"code": code, "name": name, "meaning": meaning} for code, name, meaning in DEFINITIONS}
    return {"kind": "metric_definitions", "items": [dict(catalog[code]) for code in requested]}
