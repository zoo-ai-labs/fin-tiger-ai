"""Baseline RAG: SQL-certified claims -> constrained LLM sentence -> evidence guard.

The model selects up to two authorized clauses and emits their joined sentence.
Exact clause validation deliberately avoids an unreliable 'LLM judges LLM' guard.
Both retrieval modes use this same generation/evidence contract for comparison.
"""

import hashlib
from decimal import Decimal, InvalidOperation

from pydantic import Field
from smart_money_agent.models import Strict
from smart_money_agent.errors import ModelFailure, PlanRejected
from smart_money_agent.observability import observe


class RagSummary(Strict):
    summary: str = Field(min_length=1, max_length=700)
    claim_ids: list[str] = Field(min_length=1, max_length=2)


CLAUSES = {
    "PNL_CLOSE": "目标与返回钱包的已实现盈亏接近，组内差值不超过一SOL与最大绝对盈亏百分之三十中的较大者",
    "ROI_CLOSE": "目标与返回钱包的ROI最大差距不超过十个百分点",
    "WIN_RATE_CLOSE": "目标与返回钱包的胜率最大差距不超过十个百分点",
    "TRADE_COUNT_CLOSE": "目标与返回钱包的交易次数接近，最高值不超过最低值的一点三倍",
    "FREQUENCY_CLOSE": "返回钱包的日均交易频率接近，最高值不超过最低值的一点三倍",
    "HOLDING_CLOSE": "返回钱包的持有时间中位数接近，最高值不超过最低值的一点三倍",
    "ACTIVE_COMMON": "返回钱包均在至少一半的统计天数内有交易",
    "DRAWDOWN_BOUNDED": "返回钱包的已实现回撤与投入之比均不超过百分之二十，但这不代表未来风险低",
    "VOLATILITY_BOUNDED": "返回钱包的日盈亏标准差与窗口投入之比均不超过百分之十，体现该指标下的共同波动特点",
    "GROUP_INSUFFICIENT": "当前候选数量或四项指标不足以确认共同表现，不能据此概括一致交易风格",
    "WINNER_PROFIT": "第一名在原统计窗口的已实现盈亏为{value} SOL，为本组最高正收益，不能据此推断盈利原因",
    "WINNER_LOSS": "第一名在原统计窗口的已实现盈亏为{value} SOL，仍然亏损，仅表示本组亏损较少",
    "WINNER_BREAKEVEN": "第一名在原统计窗口的已实现盈亏为{value} SOL，处于盈亏平衡",
    "WINNER_ROI": "该钱包的窗口ROI为{value}%，盈利金额排名不等于资金效率排名",
    "WINNER_SAMPLE": "该钱包有{value}次非零收益平仓样本，历史表现不代表未来收益",
    "WINNER_WIN_RATE": "该钱包的非零收益平仓胜率为{value}%，胜率本身不能解释盈利原因",
}
GROUP_CODES = set(CLAUSES) - {k for k in CLAUSES if k.startswith("WINNER_")}


def sentence(claims):
    return "；".join(c["text"] for c in claims) + "。"


def catalog_for(scope, rows, claims):
    """Reject foreign candidates/versions before any context reaches the reasoner."""
    expected = {r["evidence_id"] for r in rows}
    if (
        len(expected) != len(rows)
        or not expected
        or len(rows) > (6 if scope.scenario in {"similar_short", "similar_long"} else 5)
    ):
        raise PlanRejected("RAG_CANDIDATES_INVALID")
    for row in rows:
        if str(row["batch_id"]) != scope.batch_id or row["window_days"] != scope.window_days:
            raise PlanRejected("RAG_SCOPE_MISMATCH")
        if scope.scenario == "similar_rerank" and row["wallet_address"] not in scope.candidate_ids:
            raise PlanRejected("RAG_CANDIDATE_MISMATCH")
    catalog = {}
    for claim in claims:
        code = claim["claim_code"]
        ids = claim["evidence_ids"]
        if (
            str(claim["batch_id"]) != scope.batch_id
            or claim["window_days"] != scope.window_days
            or claim["candidate_count"] != len(rows)
            or code not in CLAUSES
            or not ids
            or not set(ids) <= expected
        ):
            raise PlanRejected("RAG_EVIDENCE_MISMATCH")
        if scope.scenario == "similar_rerank":
            if code in GROUP_CODES or set(ids) != {rows[0]["evidence_id"]}:
                raise PlanRejected("RAG_WINNER_MISMATCH")
        elif code not in GROUP_CODES or set(ids) != expected:
            raise PlanRejected("RAG_GROUP_MISMATCH")
        value = claim["value_text"]
        if code.startswith("WINNER_"):
            try:
                if not Decimal(value).is_finite():
                    raise ValueError
            except (InvalidOperation, ValueError, TypeError):
                raise PlanRejected("RAG_VALUE_INVALID") from None
        text = CLAUSES[code].format(value=value)
        fid = "R_" + hashlib.sha256((scope.request_id + code).encode()).hexdigest()[:24]
        if fid in catalog:
            raise PlanRejected("RAG_DUPLICATE_CLAIM")
        catalog[fid] = {"claim_id": fid, "code": code, "text": text, "evidence_ids": ids}
    if not catalog:
        raise PlanRejected("RAG_NO_CLAIMS")
    return catalog


def validate_summary(raw, catalog, scope):
    result = RagSummary.model_validate(raw)
    if len(result.claim_ids) != len(set(result.claim_ids)) or any(i not in catalog for i in result.claim_ids):
        raise PlanRejected("RAG_CLAIM_NOT_AUTHORIZED")
    selected = [catalog[i] for i in result.claim_ids]
    if scope.scenario == "similar_rerank" and not any(
        c["code"] in {"WINNER_PROFIT", "WINNER_LOSS", "WINNER_BREAKEVEN"} for c in selected
    ):
        raise PlanRejected("RAG_WINNER_REQUIRED")
    if result.summary != sentence(selected):
        raise PlanRejected("RAG_UNSUPPORTED_PROSE")
    return {
        "verdict": "undetermined" if any(c["code"] == "GROUP_INSUFFICIENT" for c in selected) else "mixed",
        "summary": result.summary,
        "strengths": [],
        "risks": [],
        "summary_points": [],
        "evidence_ids": list(dict.fromkeys(e for c in selected for e in c["evidence_ids"])),
        "limitations": ["仅依据当前候选和历史指标，不解释未经验证的盈利原因，也不预测未来收益。"],
    }


async def summarize(ctx):
    from pydantic import ValidationError

    mode = getattr(ctx.settings, "rag_mode", "baseline")
    with observe("rag.context_build", as_type="chain", metadata={"rag_mode": mode}):
        summary_rows = ctx.rows + ctx.target_rows
        claims = await ctx.repository.rag_claims(ctx.scope, summary_rows)
        catalog = catalog_for(ctx.scope, summary_rows, claims)
        payload = {
            "scenario": ctx.scope.scenario,
            "claims": list(catalog.values()),
            "response_schema": RagSummary.model_json_schema(),
        }
    for attempt in range(ctx.settings.json_retries + 1):
        try:
            with observe("rag.generate", as_type="chain", metadata={"rag_mode": mode}):
                raw = await ctx.model.json("rag_summary", payload, ctx.deadline)
            with observe("rag.summary_validate", as_type="guardrail"):
                ctx.analysis = validate_summary(raw, catalog, ctx.scope)
            return {"phase": "validated", "json_retry_count": attempt, "error_code": None}
        except (ValidationError, PlanRejected, ValueError):
            payload = {**payload, "validation_error": "INVALID_SUMMARY_OR_EVIDENCE"}
        except ModelFailure as exc:
            if not exc.repairable or attempt == ctx.settings.json_retries:
                ctx.fallback_code = exc.code
                return {"phase": "validated", "error_code": exc.code}
    ctx.fallback_code = "LLM_INVALID_JSON"
    return {"phase": "validated", "error_code": ctx.fallback_code}
