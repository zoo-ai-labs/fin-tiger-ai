"""No arithmetic here: SQL classifies each statement; the model selects opaque references only."""

from dataclasses import dataclass
import hashlib
from smart_money_agent.errors import PlanRejected


@dataclass(frozen=True)
class Fact:
    fact_id: str
    scope_id: str
    code: str
    evidence_id: str
    roles: tuple[str, ...]
    categories: tuple[str, ...]
    row: dict


# Each code is emitted by a fixed SQL CASE expression. No database-provided prose is trusted.
RULES = {
    "PROFILE_PERFORMANCE": (("summary",), ("performance",), "{profile_performance_text}"),
    "PROFILE_ACTIVITY": (("summary",), ("activity",), "{profile_activity_text}"),
    "PROFILE_CAUTION": (("risk", "limitation"), ("caution",), "{profile_caution_text}"),
    "PERIOD_COMPARISON": (
        ("summary",),
        ("performance",),
        "近30天已实现盈亏为{short_pnl_text} SOL，近180天为{long_pnl_text} SOL；两者差值（30D减180D）为{period_pnl_delta_text} SOL。窗口长度不同，不能据此判断收益稳定性。",
    ),
    "PNL_POSITIVE": (
        ("summary", "strength"),
        ("performance",),
        "窗口{window_text}天的已实现盈亏为{pnl_display_text} SOL，为正收益。",
    ),
    "PNL_NEGATIVE": (
        ("summary", "risk"),
        ("performance", "caution"),
        "窗口{window_text}天的已实现盈亏为{pnl_display_text} SOL，存在已实现亏损。",
    ),
    "PNL_BREAKEVEN": (
        ("summary",),
        ("performance",),
        "窗口{window_text}天的已实现盈亏为{pnl_display_text} SOL。",
    ),
    "ROI_AVAILABLE": (
        ("summary",),
        ("performance",),
        "窗口{window_text}天的ROI为{roi_percent_text}%，口径为窗口累计买入本金。",
    ),
    "ROI_UNAVAILABLE": (
        ("summary", "risk", "limitation"),
        ("caution",),
        "缺少可用的窗口投入本金，无法确定ROI。",
    ),
    "ACTIVITY_RECORDED": (
        ("summary",),
        ("activity",),
        "窗口{window_text}天记录有效交易{trade_count_text}次，涉及{token_count_text}种币。",
    ),
    "NO_ACTIVITY": (
        ("summary", "risk", "limitation"),
        ("activity", "caution"),
        "该窗口没有有效交易记录，不能推断持续交易能力。",
    ),
    "SMALL_SAMPLE": (
        ("summary", "risk", "limitation"),
        ("caution",),
        "可用的非零收益平仓样本为{closed_trades_text}次，样本有限。",
    ),
    "SAMPLE_AVAILABLE": (
        ("summary",),
        ("activity",),
        "可用非零收益平仓样本为{closed_trades_text}次；胜率为{win_rate_percent_text}%。",
    ),
    "HISTORY_ONLY": (("risk",), ("caution",), "历史表现不代表未来收益，应同时关注数据覆盖与样本局限。"),
}


class FactCatalog:
    """阶段4/6：SQL 行构造请求专属事实目录；模型只见 symbols，不计算或改写金额。"""

    def __init__(self, rows, scope):
        self.scope_id = scope.request_id
        self.facts = {}
        verdicts = set()
        for row in rows:
            if not row.get("available", True):
                continue
            if str(row["batch_id"]) != scope.batch_id:
                raise PlanRejected("BATCH_MISMATCH")
            allowed_windows = {30, 180} if scope.scenario == "wallet_period_compare" else {scope.window_days}
            if row["window_days"] not in allowed_windows:
                raise PlanRejected("WINDOW_MISMATCH")
            if scope.scenario == "similar_rerank" and row["wallet_address"] not in scope.candidate_ids:
                raise PlanRejected("CANDIDATE_MISMATCH")
            if (
                scope.wallet_address
                and scope.scenario in {"performance", "wallet_profile", "wallet_period_compare"}
                and row["wallet_address"] != scope.wallet_address
            ):
                raise PlanRejected("WALLET_MISMATCH")
            verdicts.add(row["verdict_code"])
            keys = ["profile_performance_code", "profile_activity_code", "profile_caution_code"] if scope.scenario == "wallet_profile" else [
                "pnl_claim_code",
                "roi_claim_code",
                "activity_claim_code",
                "sample_claim_code",
                "history_claim_code",
                "period_claim_code",
            ]
            for key in keys:
                code = row.get(key)
                if code is None:
                    continue
                if code not in RULES:
                    raise PlanRejected("UNREGISTERED_FACT_CODE")
                roles, categories, _ = RULES[code]
                fid = (
                    "F_"
                    + hashlib.sha256((scope.request_id + row["evidence_id"] + code).encode()).hexdigest()[:24]
                )
                self.facts[fid] = Fact(
                    fid, scope.request_id, code, row["evidence_id"], roles, categories, row
                )
        self.allowed_verdicts = verdicts | {"mixed"}
        if not self.facts:
            raise PlanRejected("NO_FACTS")

    def symbols(self):
        # Raw amounts, addresses, user messages and retrieval prose NEVER reach the reasoner.
        return [
            {
                "fact_id": f.fact_id,
                "meaning_code": f.code,
                "allowed_roles": list(f.roles),
                "profile_categories": list(f.categories),
            }
            for f in self.facts.values()
        ]

    def render(self, fid):
        fact = self.facts[fid]
        return RULES[fact.code][2].format_map(fact.row)


def render_analysis(plan, catalog):
    # 仅在 validate_plan 授权后取模板与 SQL 值渲染，模型返回内容不直接拼成业务答案。
    def claim(fid):
        return {"text": catalog.render(fid), "evidence_ids": [catalog.facts[fid].evidence_id]}

    if plan.profile_points:
        points = [{"category": p.category, **claim(p.fact_id)} for p in plan.profile_points]
        return {
            "verdict": plan.verdict,
            "summary": "。".join(p["text"] for p in points) + "。",
            "summary_points": points,
            "strengths": [], "risks": [], "limitations": [],
            "evidence_ids": list(dict.fromkeys(e for p in points for e in p["evidence_ids"])),
        }

    ids = (
        plan.summary_fact_ids
        + plan.strength_fact_ids
        + plan.risk_fact_ids
        + plan.limitation_fact_ids
        + [p.fact_id for p in plan.profile_points]
    )
    return {
        "verdict": plan.verdict,
        "summary": " ".join(catalog.render(fid) for fid in plan.summary_fact_ids),
        "strengths": [claim(fid) for fid in plan.strength_fact_ids],
        "risks": [claim(fid) for fid in plan.risk_fact_ids],
        "summary_points": [{"category": p.category, **claim(p.fact_id)} for p in plan.profile_points],
        "evidence_ids": list(dict.fromkeys(catalog.facts[fid].evidence_id for fid in ids)),
        "limitations": [catalog.render(fid) for fid in plan.limitation_fact_ids],
    }
