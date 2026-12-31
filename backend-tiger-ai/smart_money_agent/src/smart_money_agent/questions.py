"""Bilingual Q1–Q13 shortcuts shared by the UI, evaluation datasets and tests."""

from importlib.resources import files
import json

from smart_money_agent.locales import configured_locale

SHORT_WALLET = "9rMH2XFbqzb7yPfhAUEU2zV7BEE7Hu44Xuw29DHvxTuZ"
STEADY_WALLET = "8Q4xJWeLxbjXZL8U4FDBEN39wGbELezXiVh1Tt1ryFFd"
_QUESTIONS = json.loads(files("smart_money_agent").joinpath("fixtures/questions.json").read_text(encoding="utf-8"))


def question(qid, *, locale=None, short=SHORT_WALLET, long=STEADY_WALLET):
    text = _QUESTIONS[qid][configured_locale(locale)]
    if qid in {"Q4", "Q8", "Q9"}:
        return text.replace(SHORT_WALLET, str(short))
    if qid in {"Q5", "Q11"}:
        return text.replace(STEADY_WALLET, str(long))
    return text


def q1(*, locale=None):
    return question("Q1", locale=locale)


def q2(*, locale=None):
    return question("Q2", locale=locale)


def q3(*, locale=None):
    return question("Q3", locale=locale)


def q4(wallet=SHORT_WALLET, *, locale=None):
    return question("Q4", locale=locale, short=wallet)


def q5(wallet=STEADY_WALLET, *, locale=None):
    return question("Q5", locale=locale, long=wallet)


def q6(*, locale=None):
    return question("Q6", locale=locale)


def q7(*, locale=None):
    return question("Q7", locale=locale)


def q8(wallet=SHORT_WALLET, *, locale=None):
    return question("Q8", locale=locale, short=wallet)


def q9(wallet=SHORT_WALLET, *, locale=None):
    return question("Q9", locale=locale, short=wallet)


def q10(*, locale=None):
    return question("Q10", locale=locale)


def q11(wallet=STEADY_WALLET, *, locale=None):
    return question("Q11", locale=locale, long=wallet)


def q12(*, locale=None):
    return question("Q12", locale=locale)


def q13(*, locale=None):
    return question("Q13", locale=locale)


def legacy_steady(wallet=STEADY_WALLET):
    return (
        f"帮我找最多5个与钱包 {wallet} 最近180天长期稳健交易风格最接近的钱包，"
        "展示相似度、盈亏、胜率和交易次数，并根据已有数据，用一句话总结返回钱包体现稳健风格的共同特点；"
    )


LEGACY_RERANK = (
    "请对前面 Q4 返回的短线相似钱包，按原结果对应的最近30天已实现盈亏从高到低排序，"
    "并根据已有指标，用一句话点评第一名的表现特点；"
)


def q9_from_q6():
    return (
        "在上面Q6得到的这20个钱包范围内，帮我筛选最近30天已实现盈亏大于0、"
        "胜率高于70%、交易次数不少于2次的钱包，按已实现盈亏从高到低，生成最多10个钱包的观察清单。"
    )
