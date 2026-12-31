"""English display of verified analysis must preserve every evidence reference and value."""

from copy import deepcopy
from importlib.resources import files
import json
import re
from string import Formatter

import pytest

from smart_money_agent.analysis_i18n import english_analysis
from smart_money_agent.facts import RULES
from smart_money_agent.rag import CLAUSES
from smart_money_agent.responses import Analysis


def rendered(scenario, summary):
    result = english_analysis({"summary": summary}, scenario)["summary"]
    assert not re.search(r"[\u4e00-\u9fff]", result)
    return result


def test_recorded_responses_retain_metadata_precision_and_order():
    fixtures = files("smart_money_agent").joinpath("fixtures/http_mock_responses.json")
    for item in json.loads(fixtures.read_text()).values():
        source = item["analysis"]
        if not source:
            continue
        cached = deepcopy(source)
        translated = english_analysis(source, item["scenario"])
        Analysis.model_validate(translated)
        assert source == cached
        assert english_analysis(translated, item["scenario"]) == translated
        assert not re.search(r"[\u4e00-\u9fff]", json.dumps(translated, ensure_ascii=False))
        assert translated["evidence_ids"] == source["evidence_ids"]
        assert translated["verdict"] == source["verdict"]
        for key in ("strengths", "risks", "summary_points"):
            assert [{**p, "text": ""} for p in source[key]] == [{**p, "text": ""} for p in translated[key]]
        if item["scenario"] == "wallet_profile":
            assert "420.000000000000 SOL" in translated["summary"]
            assert translated["summary"] == ". ".join(p["text"] for p in translated["summary_points"]) + "."


def test_every_registered_rag_clause_and_fact_has_an_english_rendering():
    for code, pattern in CLAUSES.items():
        scenario = "similar_rerank" if code.startswith("WINNER_") else "similar_long"
        summary = rendered(scenario, pattern.format(value="-12.340") + "。")
        if "{value}" in pattern:
            assert "-12.340" in summary
    for code, (_, _, pattern) in RULES.items():
        if not code.startswith("PROFILE_"):
            values = {field: "123" for _, field, _, _ in Formatter().parse(pattern) if field}
            assert rendered("performance", pattern.format_map(values)).count("123") == len(values)
    summary = rendered("similar_short", CLAUSES["ROI_CLOSE"] + "；" + CLAUSES["WIN_RATE_CLOSE"] + "。")
    assert summary.count("10 percentage points") == 2
    assert summary.count(".") == 1
    single = rendered(
        "performance",
        RULES["ACTIVITY_RECORDED"][2].format(window_text="30", trade_count_text="1", token_count_text="1"),
    )
    assert "1 valid trade across 1 token." in single


@pytest.mark.parametrize(
    "first,second,expected",
    [
        (
            "所选钱包中，钱包1的胜率最高，钱包2的PnL最高（仍为亏损）",
            "钱包3的ROI最高，钱包4的交易次数最多",
            [
                "Wallet 1 had the highest win rate",
                "Wallet 2 had the highest PnL (still a loss)",
                "Wallet 3",
                "Wallet 4",
            ],
        ),
        (
            "所选钱包中，钱包1、钱包2的胜率并列最高，钱包2的PnL最高（盈亏平衡）",
            "钱包1的ROI在可用数据中最高（有1个钱包缺失），钱包1、钱包2、钱包3的交易次数并列最多",
            [
                "Wallet 1 and Wallet 2 tied",
                "break-even",
                "1 wallet missing",
                "Wallet 1, Wallet 2 and Wallet 3 tied",
            ],
        ),
        (
            "所选钱包中，胜率暂无可用数据，无法比较胜率高低，PnL均相同",
            "ROI暂无可用数据，无法比较ROI高低，交易次数均相同",
            ["no win rate data", "No ROI data"],
        ),
        (
            "所选钱包中，胜率均相同，PnL均相同",
            "ROI均相同，交易次数均相同，未发现这四项指标上的差异",
            ["all four metrics were identical"],
        ),
        (
            "本次仅找到一个可用代表钱包，无法比较多个钱包的胜率和PnL",
            "下表列出其PnL、ROI、胜率和交易次数，缺失项不作推断",
            ["Only one", "cannot be compared"],
        ),
    ],
)
def test_diversity_uses_exactly_two_sentences(first, second, expected):
    text = rendered("diverse_wallets", f"{first}。{second}。")
    assert text.count(".") == 2
    assert all(phrase in text for phrase in expected)


@pytest.mark.parametrize(
    "file,expected",
    [
        ("multi_view", "win rate and trade count"),
        ("metric_nearest", "3 nearest"),
        ("metric_nearest_optimized", "3 nearest"),
        ("max_diversity", "cosine distance"),
        ("max_diversity_optimized", "cosine distance"),
    ],
)
def test_comparison_sql_messages(file, expected):
    sql = files("smart_money_agent").joinpath("sql", file + ".sql").read_text()
    text = re.search(r"'([^\n]+)' AS summary_text", sql)[1].replace("'||%(per_metric_limit)s::text||'", "3")
    assert expected in rendered("similar_multi_view", text + "。")


def test_missing_profile_metrics_preserve_negative_and_zero_values():
    profile = (
        "最近180天，该钱包已实现盈亏为-15.00 SOL，ROI暂无可用数据。"
        "该钱包胜率暂无可用数据，有效交易次数为0次。"
        "ROI和胜率缺失，无法完整判断该钱包的交易表现，且历史表现不代表未来收益。"
    )
    result = rendered("wallet_profile", profile)
    assert "-15.00 SOL" in result and "0 valid trades" in result
    assert result.count("unavailable") == 2 and result.count(". ") == 2


def test_unknown_prose_is_never_reinterpreted_as_an_authorized_fact():
    text = "未经验证的表述。" + CLAUSES["WIN_RATE_CLOSE"] + "。"
    assert english_analysis({"summary": text}, "similar_short") == {"summary": text}
