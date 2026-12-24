"""Current Q1–Q13 and legacy source-bound watchlist wording shared by evaluations and integration tests."""

SHORT_WALLET = "9rMH2XFbqzb7yPfhAUEU2zV7BEE7Hu44Xuw29DHvxTuZ"
STEADY_WALLET = "8Q4xJWeLxbjXZL8U4FDBEN39wGbELezXiVh1Tt1ryFFd"


def q3():
    return "最近30天Solana胜率TOP3的钱包地址？"


def q4(wallet=SHORT_WALLET):
    return (
        f"帮我找最多2个与钱包 {wallet} 最近30天交易表现最接近的钱包，"
        "并用一句话总结它们的共同表现；"
    )


def legacy_steady(wallet=STEADY_WALLET):
    return (
        f"帮我找最多5个与钱包 {wallet} 最近180天长期稳健交易风格最接近的钱包，"
        "展示相似度、盈亏、胜率和交易次数，并根据已有数据，用一句话总结返回钱包体现稳健风格的共同特点；"
    )


LEGACY_RERANK = (
    "请对前面 Q4 返回的短线相似钱包，按原结果对应的最近30天已实现盈亏从高到低排序，"
    "并根据已有指标，用一句话点评第一名的表现特点；"
)


def q5(wallet=STEADY_WALLET):
    return (
        f"找最多5个与钱包 {wallet} 最近180天交易表现最接近的钱包，"
        "用一句话总结返回钱包体现交易表现的共同特点；"
    )


def q6():
    return (
        "查询最近30天Solana已实现盈亏前20钱包，从中选出5个交易表现差异化的钱包，"
        "请用两句话概括它们的差异，然后展示各自的指标。"
    )


def q7():
    return "请解释 PnL、胜率、ROI、交易次数这四个交易指标分别是什么意思？"


def q11(wallet="8Q4xJWeLxbjXZL8U4FDBEN39wGbELezXiVh1Tt1ryFFd"):
    return (
        f"根据已经查询到的数据，请用3句话概括钱包 {wallet}最近180天的收益、交易次数和数据解读时需要注意的地方。"
    )


def q12():
    return "筛选最近30天已实现盈亏大于0、胜率高于70%、交易次数不少于2次的钱包，按盈亏从高到低，给我最多10个的观察清单。"


def q9_from_q6():
    return (
        "在上面Q6得到的这20个钱包范围内，帮我筛选最近30天已实现盈亏大于0、"
        "胜率高于70%、交易次数不少于2次的钱包，按已实现盈亏从高到低，生成最多10个钱包的观察清单。"
    )


def q1():
    return "最近30天Solana已实现盈亏TOP8的钱包地址？"


def q2():
    return "最近180天Solana已实现盈亏TOP8的钱包地址？"


def q8(wallet=SHORT_WALLET):
    return (f"以目标钱包{wallet}最近30天数据为参照，分别从‘PnL与ROI’‘胜率与交易次数’两个角度找相近钱包，"
            "合并后最多返回5个，并标注相近角度。")


def q9(wallet=SHORT_WALLET):
    return (f"分别找出与目标钱包{wallet}最近30天的PnL、ROI、胜率、交易次数最接近的3个钱包，合并去重后展示最多12个，并标注各自在哪些指标上接近。")


def q10():
    return "从最近30天PnL前20的钱包中，选出四项指标表现差异最大的5个钱包。"


def q13():
    return "今天上海天气怎么样？"
