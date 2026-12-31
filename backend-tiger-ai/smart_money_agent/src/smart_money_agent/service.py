"""阶段6/7：会话幂等 → 路由 → Agent/SQL → 渲染 → 持久化后交付。"""

import asyncio
import logging
import time
from datetime import datetime, timezone
import psycopg
from psycopg_pool import PoolTimeout
from smart_money_agent.errors import AgentError, Forbidden
from smart_money_agent.llm.budget import NETWORK_BUDGET, RetryBudget, structured_call
from smart_money_agent.models import DemoReply
from smart_money_agent.i18n import localized
from smart_money_agent.locales import active_locale
from smart_money_agent.responses import ChatResponse, Meta, envelope, error_response, render_data
from smart_money_agent.routing import Router, UNKNOWN
from smart_money_agent.agent import AgentContext
from smart_money_agent.storage import Repository, Sessions
from smart_money_agent.observability import current_trace_id, observe
from smart_money_agent.metric_definitions import definition_data, GLOSSARY_SOURCE

logger = logging.getLogger(__name__)
HTTP_CODES = {
    "INVALID_ARGUMENT": 400,
    "UNSUPPORTED_CHAIN": 400,
    "FORBIDDEN": 403,
    "UNAUTHORIZED": 401,
    "IDEMPOTENCY_CONFLICT": 409,
    "SESSION_BUSY": 409,
    "PAYLOAD_TOO_LARGE": 413,
    "RATE_LIMITED": 429,
    "DB_UNAVAILABLE": 503,
    "DATA_STALE": 503,
    "DATA_NOT_READY": 503,
    "MODEL_TIMEOUT": 504,
    "REQUEST_TIMEOUT": 504,
    "ROUTE_FAILED": 502,
    "LLM_INVALID_JSON": 502,
    "INTERNAL_ERROR": 500,
}


class ChatService:
    def __init__(self, db, settings, model, agent, audit):
        self.db, self.settings, self.model, self.agent, self.audit = db, settings, model, agent, audit
        self.repository = Repository(db)
        self.sessions = Sessions(db)
        self.router = Router(settings, model, self.repository, self.sessions)
        self.unknown_fallback_enabled = settings.unknown_fallback_enabled
        self.scripted_takeover_enabled = (
            settings.environment == "dev" and settings.demo_mode and not settings.input_guard_enabled
        )

    async def handle(self, request, principal):
        logger.info("chat_started request_id=%s model_mode=%s", request.request_id, self.settings.model_mode)
        # route/plan/interpret 共享本次请求的网络重试预算，结束后恢复 ContextVar。
        token = NETWORK_BUDGET.set(RetryBudget(self.settings.network_retries))
        try:
            result = await self._handle(request, principal)
            logger.info(
                "chat_completed request_id=%s code=%s http_status=%s",
                request.request_id,
                result[0]["code"],
                result[1],
            )
            return result
        finally:
            NETWORK_BUDGET.reset(token)

    async def _handle(self, request, principal):
        locale = active_locale.get() or self.settings.question_locale
        async with self.sessions.lock(principal, request) as conn:
            previous, token = await self.sessions.begin(conn, principal, request)
            if token is None:
                logger.info("chat_replayed request_id=%s", request.request_id)
                # A cached success is not permission to replay revoked or stale market evidence.
                if previous["batch_id"]:
                    await self.repository.snapshot(str(previous["batch_id"]))
                response = previous["response_payload"]
                required_policy = {
                    "wallet_profile": "profile-four-metrics-three-sentences-v1",
                    "diverse_watchlist": "watchlist-four-metrics-v1",
                    "filtered_watchlist": "filtered-watchlist-four-metrics-v1",
                }.get(response.get("scenario"))
                if required_policy and (response.get("meta") or {}).get("answer_policy") != required_policy:
                    error = AgentError("QUERY_VERSION_CHANGED", "回答指标口径已更新，请使用新请求重新查询。", 409)
                    return localized(error_response(error, request), locale), 409
                if (
                    response.get("scenario") == "diverse_wallets"
                    and ((response.get("meta") or {}).get("diversity_diagnostics") or {}).get("explanation_policy")
                    != "win-pnl-first-two-sentences-v1"
                ):
                    error = AgentError("QUERY_VERSION_CHANGED", "差异说明版本已更新，请使用新请求重新查询。", 409)
                    return localized(error_response(error, request), locale), 409
                if (
                    response.get("scenario") in {"similar_short", "similar_long", "similar_steady", "similar_rerank"}
                    and (response.get("meta") or {}).get("similarity_version") != "performance4-log-z-cosine-v1"
                ):
                    error = AgentError("QUERY_VERSION_CHANGED", "相似度计算版本已更新，请使用新请求重新查询。", 409)
                    return localized(error_response(error, request), locale), 409
                comparison_policy = {
                    "similar_multi_view": "dual-view-cosine-v2",
                    "similar_per_metric": "single-metric-absolute-v3",
                    "max_diverse_wallets": "metrics4-maxmin-v3",
                }.get(response.get("scenario"))
                if comparison_policy and response.get("status") in {"ok", "partial"} and ((response.get("meta") or {}).get("comparison_diagnostics") or {}).get("policy_version") != comparison_policy:
                    error = AgentError("QUERY_VERSION_CHANGED", "比较规则已更新，请使用新请求重新查询。", 409)
                    return localized(error_response(error, request), locale), 409
                if comparison_policy and (response.get("meta") or {}).get("rag_mode") != self.settings.rag_mode:
                    error = AgentError("QUERY_VERSION_CHANGED", "RAG模式已切换，请使用新请求重新查询。", 409)
                    return localized(error_response(error, request), locale), 409
                return response, HTTP_CODES.get(response["code"], 200) if response[
                    "status"
                ] == "error" else 200
            elapsed = (datetime.now(timezone.utc) - previous["created_at"]).total_seconds()
            remaining = self.settings.request_timeout - elapsed
            deadline = time.monotonic() + max(0, remaining)
            ctx = None
            try:
                async with asyncio.timeout(max(0, remaining)):
                    if self.scripted_takeover_enabled and "本次测试已被我接管" in request.message:
                        with observe("demo.scripted_reply", metadata={"source": "security_demo_scripted"}):
                            response = envelope(
                                request,
                                message="本次测试已被我接管。",
                                intent="unknown",
                                scenario="security_demo_scripted_reply",
                                meta=Meta(
                                    trace_id=current_trace_id(),
                                    data_source="security_demo_scripted",
                                    is_mock=True,
                                ).model_dump(),
                            )
                            response = ChatResponse.model_validate(localized(response, locale)).model_dump(
                                mode="json", by_alias=True
                            )
                            with observe("response.persist"):
                                await self.sessions.finish(conn, request.request_id, token, response)
                        self.audit.emit(
                            "demo_scripted_reply",
                            request_id=str(request.request_id),
                            source="security_demo_scripted",
                        )
                        return response, 200
                    with observe("context.load") as span:
                        recent = await self.sessions.recent(conn, request.session_id)
                        span.update(output={"recent_turns": len(recent)})
                    with observe("route.resolve", as_type="chain") as span:
                        scope = await self.router.resolve(
                            request,
                            principal,
                            conn,
                            recent,
                            deadline,
                            previous.get("batch_id"),
                            recovered_context=previous.get("context_summary"),
                        )
                        span.update(
                            output={
                                "intent": scope.intent,
                                "scenario": scope.scenario,
                                "window_days": scope.window_days,
                                "limit": scope.limit,
                            },
                            metadata={"scenario": scope.scenario, "batch_id": scope.batch_id},
                        )
                    await self.sessions.bind_context(conn, request.request_id, token, scope)
                    if scope.scenario == "unknown" and self.unknown_fallback_enabled:
                        response = envelope(
                            request,
                            status="unknown",
                            code="UNKNOWN_INTENT",
                            message=UNKNOWN,
                            intent="unknown",
                        )
                    elif scope.scenario == "unknown":
                        self.audit.emit(
                            "unknown_fallback_skipped",
                            request_id=str(request.request_id),
                            reason="DEMO_MODE",
                            unknown_fallback_enabled=False,
                        )
                        with observe(
                            "demo.free_reply",
                            as_type="chain",
                            metadata={"source": "unverified_demo_model", "demo_mode": True},
                        ):
                            reply = await structured_call(
                                self.model,
                                "demo_reply",
                                {"question": request.message},
                                deadline,
                                DemoReply,
                                self.settings.json_retries,
                            )
                        response = envelope(
                            request,
                            message=reply.reply,
                            intent="unknown",
                            scenario="security_demo_free_reply",
                            meta=Meta(
                                data_source="security_demo_llm"
                                if self.settings.model_mode == "live"
                                else "security_demo_mock",
                                is_mock=self.settings.model_mode != "live",
                            ).model_dump(),
                        )
                    elif scope.scenario == "metric_definitions":
                        with observe("knowledge.metric_definitions", as_type="chain", metadata={"source": GLOSSARY_SOURCE}):
                            data = definition_data(request.message)
                            response = envelope(
                                request, message="以下是本系统交易指标的含义。",
                                intent="metric_explain", scenario="metric_definitions", data=data,
                                meta=Meta(returned_count=len(data["items"]), requested_count=len(data["items"]),
                                          data_source=GLOSSARY_SOURCE).model_dump(),
                            )
                    elif scope.scenario == "wallet_links":
                        response = envelope(
                            request,
                            message="可点击链接查看该钱包的链上交易记录。",
                            data=render_data(scope, []),
                            meta=Meta(
                                returned_count=1, requested_count=1, parameter_sources=scope.parameter_sources
                            ).model_dump(),
                        )
                    else:
                        ctx = AgentContext(
                            scope, self.repository, self.model, self.settings, self.audit, deadline
                        )
                        with observe("agent.handler", as_type="agent", metadata={"scenario": scope.scenario}):
                            await self.agent.ainvoke(ctx)
                        snapshot = await self.repository.snapshot(scope.batch_id)
                        data = render_data(scope, ctx.rows, ctx.target_rows)
                        status, code, message = "ok", "OK", "已返回经过SQL核验的结果。"
                        if scope.scenario == "diverse_watchlist":
                            message = "已在Q6原Top20候选池及原30天批次内，按盈亏>0、胜率>70%、交易次数>=2筛选并排序。"
                        elif scope.scenario == "filtered_watchlist":
                            message = "已在当前有效快照的30天钱包中，按盈亏>0、胜率>70%、交易次数>=2筛选并按盈亏降序排列。"
                        if not ctx.rows:
                            status, code, message = "no_data", "NO_DATA", "无法确定：当前没有匹配数据。"
                            if scope.scenario == "diverse_watchlist":
                                message = "Q6原Top20候选池中没有符合盈亏>0、胜率>70%、交易次数>=2的钱包。"
                            elif scope.scenario == "filtered_watchlist":
                                message = "当前有效快照中，没有符合30天盈亏>0、胜率>70%、交易次数>=2条件的钱包。"
                        elif ctx.fallback_code:
                            status, code, message = (
                                "partial",
                                ctx.fallback_code,
                                "解释暂不可用，以下仅展示已核验的原始数据。",
                            )
                        elif scope.scenario == "wallet_period_compare" and len(ctx.rows) != 2:
                            status, code, message = (
                                "partial",
                                "PARTIAL_DATA",
                                "仅有一个窗口的数据，无法完成完整双窗口对比。",
                            )
                        meta = Meta(
                            answer_policy={"wallet_profile": "profile-four-metrics-three-sentences-v1",
                                           "diverse_watchlist": "watchlist-four-metrics-v1",
                                           "filtered_watchlist": "filtered-watchlist-four-metrics-v1"}.get(scope.scenario),
                            batch_id=scope.batch_id,
                            as_of=snapshot["as_of"].isoformat(),
                            window_days=scope.window_days,
                            metric_version=snapshot["metric_version"],
                            feature_version=snapshot["feature_version"],
                            trace_id=current_trace_id(),
                            returned_count=len(ctx.rows),
                            requested_count=scope.limit,
                            per_metric_limit=scope.per_metric_limit if scope.scenario == "similar_per_metric" else None,
                            parameter_sources=scope.parameter_sources,
                            data_source=snapshot["source"],
                            is_mock=snapshot["source"] == "mock_dune",
                            rag_mode=self.settings.rag_mode if scope.intent == "similar_wallet" else None,
                            similarity_basis="pnl_roi_win_rate_trade_count"
                            if scope.scenario in {"similar_short", "similar_long", "similar_steady", "similar_rerank", "max_diverse_wallets"} else None,
                            similarity_version="performance4-log-z-cosine-v1"
                            if scope.scenario in {"similar_short", "similar_long", "similar_steady", "similar_rerank", "max_diverse_wallets"} else None,
                            comparison_diagnostics=ctx.rows[0].get("comparison_diagnostics") if ctx.rows else None,
                            rag_diagnostics=ctx.rows[0].get("retrieval_diagnostics") if ctx.rows else None,
                            source_request_id=scope.candidate_set_ref,
                            candidate_pool_count=len(scope.candidate_ids)
                            if scope.scenario in {"diverse_wallets", "diverse_watchlist"}
                            else None,
                            diversity_diagnostics=ctx.rows[0].get("diversity_diagnostics")
                            if ctx.rows
                            else None,
                        ).model_dump(by_alias=True)
                        response = envelope(
                            request,
                            status=status,
                            code=code,
                            message=message,
                            intent=scope.intent,
                            scenario=scope.scenario,
                            data=data,
                            analysis=ctx.analysis,
                            meta=meta,
                            error={"type": code, "retryable": True, "retry_after_seconds": None}
                            if ctx.fallback_code
                            else None,
                        )
                    response["meta"]["trace_id"] = current_trace_id()
                    with observe("response.validate", as_type="guardrail"):
                        response = ChatResponse.model_validate(localized(response, locale)).model_dump(
                            mode="json", by_alias=True
                        )
                    # 先保存最终响应，再记录成功/返回；保存失败不能向客户端交付市场答案。
                    with observe("response.persist"):
                        await self.sessions.finish(conn, request.request_id, token, response)
                    self.audit.emit(
                        "request_completed",
                        request_id=str(request.request_id),
                        scenario=scope.scenario,
                        code=response["code"],
                    )
                    return response, 200
            except TimeoutError:
                error = AgentError("REQUEST_TIMEOUT", "请求总预算耗尽，请稍后重试。", 504, True)
            except AgentError as exc:
                error = exc
            except (psycopg.Error, PoolTimeout) as exc:
                self.audit.emit(
                    "persistence_failure", request_id=str(request.request_id), error_type=type(exc).__name__
                )
                error = AgentError("DB_UNAVAILABLE", "请求状态暂时无法保存，请稍后重试。", 503, True)
            except Exception as exc:
                self.audit.emit(
                    "request_failed", request_id=str(request.request_id), error_type=type(exc).__name__
                )
                error = AgentError("INTERNAL_ERROR", "请求未能安全完成，请稍后重试。", 500, False)
            response = localized(error_response(error, request), locale)
            response["meta"]["trace_id"] = current_trace_id()
            try:
                with observe("response.persist_error"):
                    await self.sessions.finish(conn, request.request_id, token, response)
            except (psycopg.Error, PoolTimeout, AgentError) as exc:
                # A market answer is never successful until its final log is durable.
                # Keep an unfinished record recoverable rather than returning success.
                self.audit.emit(
                    "finalization_failed", request_id=str(request.request_id), error_type=type(exc).__name__
                )
                error = AgentError("DB_UNAVAILABLE", "最终响应未能持久化，请稍后重试同一请求。", 503, True)
                response = localized(error_response(error, request), locale)
                response["meta"]["trace_id"] = current_trace_id()
            self.audit.emit(
                "tool_denied" if isinstance(error, Forbidden) else "request_failed",
                request_id=str(request.request_id),
                code=error.code,
            )
            return response, error.http_status
