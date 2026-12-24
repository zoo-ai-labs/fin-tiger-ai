"""阶段4：只接受本次 SQL 事实目录中的 ID，按用途和画像类别逐项授权。"""

import logging
from smart_money_agent.errors import PlanRejected
from smart_money_agent.models import InterpretationPlan

logger = logging.getLogger(__name__)


def validate_plan(raw, catalog, scope):
    # schema 拒绝自由文本/数字字段；后续校验拒绝跨请求、跨用途和示例中的事实 ID。
    plan = InterpretationPlan.model_validate(raw)
    if plan.verdict not in catalog.allowed_verdicts:
        raise PlanRejected("VERDICT_NOT_AUTHORIZED")
    for field, role in [
        ("summary_fact_ids", "summary"),
        ("strength_fact_ids", "strength"),
        ("risk_fact_ids", "risk"),
        ("limitation_fact_ids", "limitation"),
    ]:
        ids = getattr(plan, field)
        if len(ids) != len(set(ids)):
            raise PlanRejected("DUPLICATE_FACT")
        for fid in ids:
            fact = catalog.facts.get(fid)
            if not fact or fact.scope_id != catalog.scope_id or fact.scope_id != scope.request_id:
                raise PlanRejected("FACT_SCOPE_MISMATCH")
            if role not in fact.roles:
                raise PlanRejected("FACT_ROLE_MISMATCH")
    if plan.verdict == "positive_with_risks" and not (plan.risk_fact_ids or plan.limitation_fact_ids):
        raise PlanRejected("RISKS_REQUIRED")
    if plan.verdict == "undetermined" and not plan.limitation_fact_ids:
        raise PlanRejected("LIMITATIONS_REQUIRED")
    if scope.scenario == "wallet_profile":
        if [p.category for p in plan.profile_points] != ["performance", "activity", "caution"]:
            raise PlanRejected("PROFILE_CATEGORIES_INVALID")
        for point in plan.profile_points:
            fact = catalog.facts.get(point.fact_id)
            required = {"performance": "PROFILE_PERFORMANCE", "activity": "PROFILE_ACTIVITY", "caution": "PROFILE_CAUTION"}
            if not fact or fact.scope_id != scope.request_id or point.category not in fact.categories or fact.code != required[point.category]:
                raise PlanRejected("PROFILE_FACT_NOT_AUTHORIZED")
    elif plan.profile_points:
        raise PlanRejected("UNEXPECTED_PROFILE")
    logger.info("fact_plan_validated request_id=%s scenario=%s", scope.request_id, scope.scenario)
    return plan
