"""阶段2（11.5.1）：单 Agent 三分支，模型/仓储均为内存替身。
阅读链路：context → SingleAgent.ainvoke → RunnableBranch → rank/deterministic_branch
→ ToolGate.authorize → MemoryRepository.query → interpret。
空 rows 仍是有效观察；测试关注调用次数、分支和隔离，不验证 SQL 数据。
"""

import asyncio
import logging
from types import SimpleNamespace
from uuid import uuid4

import pytest
from langchain_core.tracers.context import collect_runs
from smart_money_agent.agent import AgentContext, SingleAgent
from smart_money_agent.errors import AgentError, Forbidden
from smart_money_agent.llm.providers import MockModel
from smart_money_agent.security.tool_gate import Scope


class MemoryRepository:
    """记录已授权工具调用，返回内存 rows；不代替真实 SQL 集成验收。"""

    def __init__(self, rows=None):
        self.calls = []
        self.rows = rows or []

    async def query(self, tool, scope):
        self.calls.append((tool, scope.request_id))
        return self.rows

    async def target_metrics(self, scope):
        self.calls.append(("target_metrics", scope.request_id))
        return []


class MemoryAudit:
    def emit(self, *args, **kwargs):
        pass


def context(intent, scenario, model=None, rows=None):
    scope = Scope("test-owner", str(uuid4()), str(uuid4()), intent, scenario, str(uuid4()), 30, limit=5)
    return AgentContext(
        scope,
        MemoryRepository(rows),
        model or MockModel(),
        SimpleNamespace(max_tool_calls=4, json_retries=2),
        MemoryAudit(),
        9999999999,
    )


class TestSingleAgentUnit:
    async def test_execution_logs_show_branch_and_authorization_without_rows(self, caplog):
        caplog.set_level(logging.INFO)
        ctx = context("rank_query", "top_wallets", rows=[{"private_row_marker": "secret-value"}])
        ctx.fallback_code = "LLM_INVALID_JSON"  # 仅检查编排日志，不构建事实目录。
        await SingleAgent().ainvoke(ctx)
        for event in ("agent_started", "agent_plan", "tool_authorized", "agent_completed"):
            assert event in caplog.text
        assert str(ctx.scope.request_id) in caplog.text and "row_count=1" in caplog.text
        assert "private_row_marker" not in caplog.text and "secret-value" not in caplog.text

    @pytest.mark.parametrize(
        "intent,scenario,tool",
        [
            ("rank_query", "top_wallets", "rank_wallets"),
            ("similar_wallet", "similar_short", "similar_wallets"),
            ("wallet_evaluate", "performance", "wallet_evaluate"),
        ],
    )
    async def test_three_handlers_share_one_executor(self, intent, scenario, tool):
        # 空 rows 故意跳过事实解读，独立核验分支选择和工具授权。
        ctx = context(intent, scenario)
        result = await SingleAgent().ainvoke(ctx)
        assert ctx.repository.calls == [(tool, ctx.scope.request_id)]
        assert result["phase"] == "validated" and result["tool_step_count"] == 1
        assert ctx.analysis is None

    async def test_invalid_intent_stops_before_tools(self):
        ctx = context("unknown", "unknown")
        with pytest.raises(AgentError):
            await SingleAgent().ainvoke(ctx)
        assert ctx.repository.calls == []

    async def test_malicious_planner_stops_before_repository(self):
        class InjectedModel(MockModel):
            async def json(self, *args):
                return {"action": "call", "tool_id": "transfer_sol", "args": {"amount": "99"}}

        ctx = context("rank_query", "top_wallets", InjectedModel())
        with pytest.raises(Forbidden):
            await SingleAgent().ainvoke(ctx)
        assert ctx.repository.calls == []

    async def test_langchain_trace_receives_controls_only(self):
        # Capture actual LangChain callback payloads, not a mock of the Runnable machinery.
        ctx = context("similar_wallet", "similar_short", rows=[{"secret_business_marker": "never_trace"}])
        ctx.fallback_code = "LLM_INVALID_JSON"  # permits raw evidence fallback; no fact construction
        with collect_runs() as collector:
            await SingleAgent().ainvoke(ctx)
        await asyncio.sleep(0)
        assert collector.traced_runs

        def payloads(run):
            return [run.inputs, run.outputs] + [v for child in run.child_runs for v in payloads(child)]

        payload = str([payloads(run) for run in collector.traced_runs])
        assert "never_trace" not in payload and "secret_business_marker" not in payload
        assert ctx.scope.request_id in payload and "validated" in payload

    async def test_concurrent_requests_do_not_share_buffers(self):
        a = context("rank_query", "top_wallets")
        b = context("similar_wallet", "similar_short")
        executor = SingleAgent()
        results = await asyncio.gather(executor.ainvoke(a), executor.ainvoke(b))
        assert results[0]["request_id"] != results[1]["request_id"]
        assert a.repository.calls[0][0] == "rank_wallets" and b.repository.calls[0][0] == "similar_wallets"

    async def test_react_observes_empty_result_and_finishes(self):
        # 第一次 plan 选 call，仓储返回空集合；第二次收到 has_rows=False 后选 finish。
        calls = []

        class ObservingModel(MockModel):
            async def json(self, purpose, payload, deadline):
                assert purpose == "plan"
                calls.append(payload)
                return await super().json(purpose, payload, deadline)

        ctx = context("rank_query", "top_wallets", ObservingModel())
        await SingleAgent().ainvoke(ctx)
        assert len(calls) == 2 and calls[0]["observation"] is None
        assert calls[1]["observation"] == {"tool_id": "rank_wallets", "executed": True, "has_rows": False}
        assert len(ctx.repository.calls) == 1
