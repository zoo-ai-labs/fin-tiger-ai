"""Q6: two certified conclusions (win rate/PnL first), followed by separate metric data."""

import hashlib
from pydantic import Field, ValidationError
from smart_money_agent.models import Strict
from smart_money_agent.errors import ModelFailure, PlanRejected
from smart_money_agent.observability import observe


class DiversitySummary(Strict):
    summary: str = Field(min_length=1, max_length=2200)
    claim_ids: list[str] = Field(min_length=2, max_length=2)


def catalog_for(scope, rows):
    if not 1 <= len(rows) <= min(5, scope.limit) or len({r["wallet_address"] for r in rows}) != len(rows):
        raise PlanRejected("DIVERSITY_MEMBERS_INVALID")
    if [r.get("rank") for r in rows] != list(range(1, len(rows) + 1)):
        raise PlanRejected("DIVERSITY_NUMBERING_INVALID")
    for row in rows:
        if str(row["batch_id"]) != scope.batch_id or row["window_days"] != 30:
            raise PlanRejected("DIVERSITY_SCOPE_INVALID")
        if not 1 <= row["pnl_rank"] <= 20:
            raise PlanRejected("DIVERSITY_POOL_INVALID")
    if len({(r["conclusion_win_pnl"], r["conclusion_roi_trades"]) for r in rows}) != 1:
        raise PlanRejected("DIVERSITY_COMPARISON_INVALID")
    claims = [
        (rows[0]["conclusion_win_pnl"], "DIVERSITY_WIN_RATE_PNL"),
        (rows[0]["conclusion_roi_trades"], "DIVERSITY_ROI_TRADES"),
    ]
    if any(not text or "。" in text for text, _ in claims):
        raise PlanRejected("DIVERSITY_SENTENCE_INVALID")
    return [
        {
            "claim_id": "D_" + hashlib.sha256((scope.request_id + str(i)).encode()).hexdigest()[:24],
            "code": code,
            "text": text,
            "evidence_ids": [r["evidence_id"] for r in rows],
        }
        for i, (text, code) in enumerate(claims)
    ]


def validate_summary(raw, claims):
    result = DiversitySummary.model_validate(raw)
    # Exactly two SQL-certified sentences, priority and all-member evidence are mandatory.
    if (
        result.claim_ids != [c["claim_id"] for c in claims]
        or len(claims) != 2
        or result.summary != "。".join(c["text"] for c in claims) + "。"
    ):
        raise PlanRejected("DIVERSITY_EVIDENCE_INVALID")
    return {
        "verdict": "mixed",
        "summary": result.summary,
        "strengths": [],
        "risks": [],
        "summary_points": [],
        "evidence_ids": list(dict.fromkeys(i for c in claims for i in c["evidence_ids"])),
        "limitations": ["仅比较同批次30天Top20中所选钱包的PnL、ROI、胜率和交易次数；历史表现差异不代表未来收益或风险分散保证。"],
    }


async def summarize_diversity(ctx):
    with observe("diversity.context", as_type="chain"):
        claims = catalog_for(ctx.scope, ctx.rows)
    payload = {
        "scenario": "diverse_wallets",
        "claims": claims,
        "response_schema": DiversitySummary.model_json_schema(),
    }
    for attempt in range(ctx.settings.json_retries + 1):
        try:
            with observe("diversity.generate", as_type="chain"):
                raw = await ctx.model.json("rag_summary", payload, ctx.deadline)
            ctx.analysis = validate_summary(raw, claims)
            return {"phase": "validated", "json_retry_count": attempt, "error_code": None}
        except (ValidationError, PlanRejected, ValueError):
            payload = {**payload, "validation_error": "INVALID_DIVERSITY_EVIDENCE"}
        except ModelFailure as exc:
            if not exc.repairable or attempt == ctx.settings.json_retries:
                ctx.fallback_code = exc.code
                return {"phase": "validated", "error_code": exc.code}
    ctx.fallback_code = "LLM_INVALID_JSON"
    return {"phase": "validated", "error_code": ctx.fallback_code}
