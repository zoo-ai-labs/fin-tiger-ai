"""LangChain single agent: bounded planning, authorized read tools, fact-only interpretation.

Only small control objects enter Runnables. Business rows stay in a closure's
request-local context, so callbacks cannot accidentally receive entire SQL results.
No workflow graph or framework checkpoint store is required.
"""

from dataclasses import dataclass, field
import logging
from pydantic import ValidationError
from langchain_core.runnables import RunnableBranch, RunnableLambda
from smart_money_agent.models import ToolProposal, InterpretationPlan
from smart_money_agent.llm.budget import structured_call
from smart_money_agent.errors import AgentError, ModelFailure, PlanRejected
from smart_money_agent.security.tool_gate import ToolGate
from smart_money_agent.security.output_guard import validate_plan
from smart_money_agent.facts import FactCatalog, render_analysis
from smart_money_agent.observability import observe, traced

logger = logging.getLogger(__name__)


@dataclass
class AgentContext:
    scope: object
    repository: object
    model: object
    settings: object
    audit: object
    deadline: float
    rows: list = field(default_factory=list)
    target_rows: list = field(default_factory=list)
    analysis: dict | None = None
    fallback_code: str | None = None


async def rank(ctx: AgentContext):
    """Q1/Q2/Q3/Q9：Jev 提议 call/finish → ToolGate 授权 → 仓储执行固定 SQL。"""
    gate = ToolGate()
    repetitions = {}
    calls = 0
    observation = None
    for iteration in range(ctx.settings.max_tool_calls + 1):
        with observe(
            "agent.step", as_type="chain", metadata={"iteration": iteration, "completed_calls": calls}
        ) as step:
            try:
                proposal = await structured_call(
                    ctx.model,
                    "plan",
                    {
                        "tool_id": gate.REGISTRY[ctx.scope.scenario],
                        "allowed_args": gate.public_args(ctx.scope),
                        "completed_calls": calls,
                        "observation": observation,
                        "response_schema": ToolProposal.model_json_schema(),
                    },
                    ctx.deadline,
                    ToolProposal,
                    ctx.settings.json_retries,
                )
            except ModelFailure as exc:
                # Keep already-authorized SQL evidence when a later planning step fails.
                if not ctx.rows:
                    raise
                ctx.fallback_code = exc.code
                logger.info("agent_sql_fallback request_id=%s code=%s", ctx.scope.request_id, exc.code)
                break
            step.update(
                output={"action": proposal.action, "tool_id": proposal.tool_id, "completed_calls": calls}
            )
            logger.info(
                "agent_plan request_id=%s action=%s completed_calls=%s",
                ctx.scope.request_id,
                proposal.action,
                calls,
            )
            if proposal.action == "finish":
                if not calls:
                    raise ModelFailure("LLM_INVALID_JSON")
                break
            with observe(
                "tool.authorize",
                as_type="guardrail",
                metadata={"tool_id": proposal.tool_id, "scenario": ctx.scope.scenario},
            ):
                tool = gate.authorize(proposal, ctx.scope)
            repetitions[tool] = repetitions.get(tool, 0) + 1
            if calls >= ctx.settings.max_tool_calls or repetitions[tool] > 2:
                step.update(level="WARNING", status_message="AGENT_LIMIT")
                ctx.fallback_code = "AGENT_LIMIT"
                logger.info("agent_limit request_id=%s completed_calls=%s", ctx.scope.request_id, calls)
                break
            with observe("tool." + tool, as_type="tool") as span:
                ctx.rows = await ctx.repository.query(tool, ctx.scope)
                span.update(metadata={"row_count": len(ctx.rows)})
            calls += 1
            observation = {"tool_id": tool, "executed": True, "has_rows": bool(ctx.rows)}
            ctx.audit.emit(
                "tool_executed",
                request_id=ctx.scope.request_id,
                batch_id=ctx.scope.batch_id,
                scenario=ctx.scope.scenario,
            )
    return {"phase": "retrieved", "tool_step_count": calls}


async def deterministic_branch(ctx: AgentContext):
    """Q4–Q8 先取证据：相似检索/重排或钱包指标，无需 ReAct 自由选择工具。"""
    gate = ToolGate()
    proposal = ToolProposal(
        action="call", tool_id=gate.REGISTRY[ctx.scope.scenario], args=gate.public_args(ctx.scope)
    )
    with observe(
        "tool.authorize",
        as_type="guardrail",
        metadata={"tool_id": proposal.tool_id, "scenario": ctx.scope.scenario},
    ):
        tool = gate.authorize(proposal, ctx.scope)
    with observe("tool." + tool, as_type="tool") as span:
        ctx.rows = await ctx.repository.query(tool, ctx.scope)
        span.update(metadata={"row_count": len(ctx.rows)})
    if ctx.rows and ctx.scope.scenario in {"similar_short", "similar_long", "similar_multi_view", "similar_per_metric"}:
        ctx.target_rows = await ctx.repository.target_metrics(ctx.scope)
    return {"phase": "retrieved", "tool_step_count": 1}


async def interpret(ctx: AgentContext):
    if ctx.rows and not ctx.fallback_code and ctx.scope.intent == "similar_wallet":
        if ctx.scope.scenario in {"similar_multi_view", "similar_per_metric", "max_diverse_wallets"}:
            from smart_money_agent.comparisons import summarize_comparison
            return await summarize_comparison(ctx)
        if ctx.scope.scenario == "diverse_wallets":
            from smart_money_agent.diversity import summarize_diversity
            return await summarize_diversity(ctx)
        from smart_money_agent.rag import summarize

        return await summarize(ctx)
    # Q1/Q2/Q3/Q9 纯检索直接交付；旧双窗口比较在下方渲染SQL事实。
    if not ctx.rows or ctx.fallback_code or ctx.scope.scenario not in {"performance", "wallet_profile"}:
        logger.info(
            "interpretation_skipped request_id=%s scenario=%s row_count=%s fallback_code=%s",
            ctx.scope.request_id,
            ctx.scope.scenario,
            len(ctx.rows),
            ctx.fallback_code,
        )
        if ctx.rows and not ctx.fallback_code and ctx.scope.scenario == "wallet_period_compare":
            # Legacy comparison renders SQL facts without an interpretation model.
            catalog = FactCatalog(ctx.rows, ctx.scope)
            summary = [f.fact_id for f in catalog.facts.values() if f.code == "PERIOD_COMPARISON"][:1]
            if not summary:
                summary = [f.fact_id for f in catalog.facts.values() if "summary" in f.roles][:1]
            plan = InterpretationPlan(
                verdict="mixed",
                summary_fact_ids=summary,
                strength_fact_ids=[],
                risk_fact_ids=[],
                limitation_fact_ids=[],
                profile_points=[],
            )
            ctx.analysis = render_analysis(validate_plan(plan.model_dump(), catalog, ctx.scope), catalog)
            logger.info("comparison_rendered request_id=%s source=sql_facts", ctx.scope.request_id)
        return {"phase": "validated", "error_code": ctx.fallback_code}
    catalog = FactCatalog(ctx.rows, ctx.scope)
    logger.info(
        "interpretation_started request_id=%s scenario=%s fact_count=%s",
        ctx.scope.request_id,
        ctx.scope.scenario,
        len(catalog.facts),
    )
    payload = {
        "scenario": ctx.scope.scenario,
        "response_schema": InterpretationPlan.model_json_schema(),
        "facts": catalog.symbols(),
        "allowed_verdicts": sorted(catalog.allowed_verdicts),
    }
    for attempt in range(ctx.settings.json_retries + 1):
        try:
            raw = await ctx.model.json("interpret", payload, ctx.deadline)
            with observe("interpretation.validate", as_type="guardrail"):
                plan = validate_plan(raw, catalog, ctx.scope)
            ctx.analysis = render_analysis(plan, catalog)
            logger.info("interpretation_completed request_id=%s attempt=%s", ctx.scope.request_id, attempt)
            return {"phase": "validated", "json_retry_count": attempt, "error_code": None}
        except (ValidationError, PlanRejected, ValueError) as exc:
            ctx.audit.emit(
                "interpretation_plan_invalid",
                request_id=ctx.scope.request_id,
                error_type=type(exc).__name__,
                attempt=attempt,
            )
            payload = {**payload, "validation_error": "INVALID_PLAN_OR_FACT_REFERENCE"}
        except ModelFailure as exc:
            if exc.repairable and attempt < ctx.settings.json_retries:
                payload = {**payload, "validation_error": "INVALID_JSON"}
                continue
            ctx.fallback_code = exc.code
            logger.info("interpretation_fallback request_id=%s code=%s", ctx.scope.request_id, exc.code)
            return {"phase": "validated", "error_code": exc.code}
    ctx.fallback_code = "LLM_INVALID_JSON"
    logger.info("interpretation_fallback request_id=%s code=LLM_INVALID_JSON", ctx.scope.request_id)
    return {
        "phase": "validated",
        "json_retry_count": ctx.settings.json_retries,
        "error_code": ctx.fallback_code,
    }


class SingleAgent:
    """One executor, three handlers; only the rank handler has a bounded ReAct loop."""

    async def ainvoke(self, context: AgentContext):
        logger.info(
            "agent_started request_id=%s intent=%s scenario=%s",
            context.scope.request_id,
            context.scope.intent,
            context.scope.scenario,
        )

        @traced("langchain.rank_react", as_type="chain")
        async def retrieve_rank(control):
            outcome = await rank(context)
            return {**control, **outcome}

        @traced("langchain.pgvector_rag", as_type="chain")
        async def retrieve_similar(control):
            outcome = await deterministic_branch(context)
            return {**control, **outcome}

        @traced("langchain.evaluation_evidence", as_type="chain")
        async def retrieve_evaluation(control):
            outcome = await deterministic_branch(context)
            return {**control, **outcome}

        async def invalid(control):
            raise AgentError("INVALID_ARGUMENT", "当前问题没有可用的Agent处理器。", 400)

        @traced("langchain.fact_only_interpretation", as_type="chain")
        async def explain(control):
            outcome = await interpret(context)
            return {**control, **outcome}

        # 阶段2先读这里：三分支只传控制字段；SQL rows 保留在请求独立的 context 中。
        # rank_query → rank/ReAct；similar_wallet → 固定检索；wallet_evaluate → 取证据再解读。
        branches = RunnableBranch(
            (lambda c: c["intent"] == "rank_query", RunnableLambda(retrieve_rank, name="rank_react")),
            (
                lambda c: c["intent"] == "similar_wallet",
                RunnableLambda(retrieve_similar, name="pgvector_rag"),
            ),
            (
                lambda c: c["intent"] == "wallet_evaluate",
                RunnableLambda(retrieve_evaluation, name="evaluation_evidence"),
            ),
            RunnableLambda(invalid, name="invalid_intent"),
        )
        chain = branches | RunnableLambda(explain, name="fact_only_interpretation")
        result = await chain.ainvoke(
            {
                "request_id": context.scope.request_id,
                "scenario": context.scope.scenario,
                "intent": context.scope.intent,
                "phase": "received",
            },
            config={"run_name": "single_agent", "metadata": {"architecture": "jev-three-branches-v1"}},
        )
        logger.info(
            "agent_completed request_id=%s phase=%s tool_step_count=%s row_count=%s fallback_code=%s",
            context.scope.request_id,
            result["phase"],
            result["tool_step_count"],
            len(context.rows),
            context.fallback_code,
        )
        return result
