import asyncio
import hashlib
import json
import logging
from contextlib import asynccontextmanager
from uuid import uuid4
from importlib.resources import files
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool
from smart_money_agent.errors import AgentError, Forbidden
from smart_money_agent.models import validate_address
from smart_money_agent.observability import observe, traced

logger = logging.getLogger(__name__)


class Database:
    def __init__(self, settings):
        self.settings = settings
        self.reader = self.pool(settings.reader_dsn, readonly=True)
        self.session = self.pool(settings.session_dsn)

    def pool(self, dsn, readonly=False):
        # 表名始终显式限定smart_money；public只用于已安装的pgvector类型/运算符。
        options = (
            f"-c timezone=UTC -c statement_timeout={self.settings.sql_timeout_ms} "
            "-c search_path=pg_catalog,smart_money,public"
        )
        if readonly:
            options += " -c default_transaction_read_only=on"
        return AsyncConnectionPool(
            dsn.get_secret_value(),
            open=False,
            min_size=1,
            max_size=8,
            timeout=3,
            kwargs={"autocommit": True, "row_factory": dict_row, "options": options},
        )

    async def open(self):
        for pool in [self.reader, self.session]:
            await pool.open(wait=True)

    async def close(self):
        for pool in [self.session, self.reader]:
            await pool.close()


class Repository:
    TEMPLATES = {
        "rank_wallets": "rank.sql",
        "rank_wallets_by_win_rate": "rank_win_rate.sql",
        "watchlist": "watchlist.sql",
        "filtered_watchlist": "filtered_watchlist.sql",
        "watchlist_from_diverse": "watchlist_from_diverse.sql",
        "compare_wallet_periods": "compare.sql",
        "wallet_evaluate": "evaluate.sql",
        "similar_wallets": "similar.sql",
        "rerank_existing": "rerank.sql",
        "diverse_wallets": "diverse.sql",
        "multi_view_wallets": "multi_view.sql",
        "metric_nearest_wallets": "metric_nearest.sql",
        "max_diverse_wallets": "max_diversity.sql",
    }

    def __init__(self, db):
        self.db = db
        self.rag_mode = getattr(getattr(db, "settings", None), "rag_mode", "baseline")
        self.template_names = dict(self.TEMPLATES)
        if self.rag_mode == "optimized":
            self.template_names["similar_wallets"] = "similar_optimized.sql"
            self.template_names["metric_nearest_wallets"] = "metric_nearest_optimized.sql"
            self.template_names["max_diverse_wallets"] = "max_diversity_optimized.sql"
        self.templates = {
            k: files("smart_money_agent").joinpath("sql/" + v).read_text()
            for k, v in self.template_names.items()
        }
        self.profile_template = files("smart_money_agent").joinpath("sql/profile.sql").read_text()
        self.metrics4_ctes = files("smart_money_agent").joinpath("sql/metrics4_ctes.sql").read_text()
        self.templates = {
            key: value.replace("-- METRICS4_RECURSIVE_CTES", self.metrics4_ctes.replace("WITH population", "WITH RECURSIVE population", 1))
                      .replace("-- METRICS4_CTES", self.metrics4_ctes)
            for key, value in self.templates.items()
        }
        self.template_hash = hashlib.sha256(("".join(self.templates.values()) + self.profile_template).encode()).hexdigest()
        self.rag_context_template = files("smart_money_agent").joinpath("sql/rag_context.sql").read_text()

    @traced("database.select")
    async def select(self, sql, params):
        for attempt in range(2):
            try:
                async with self.db.reader.connection() as conn:
                    with observe("database.execute"):
                        return await (await conn.execute(sql, params)).fetchall()
            except psycopg.errors.QueryCanceled:
                logger.warning("sql_timeout", extra={"template_hash": self.template_hash})
                raise AgentError("DB_UNAVAILABLE", "本地查询超时，无法确定结果。", 503, True) from None
            except psycopg.OperationalError as exc:
                logger.warning(
                    "sql_transient_failure", extra={"error_type": type(exc).__name__, "attempt": attempt}
                )
                if attempt:
                    raise AgentError("DB_UNAVAILABLE", "本地数据库暂时不可用。", 503, True) from None
                await asyncio.sleep(0.02)
            except psycopg.Error as exc:
                logger.error(
                    "sql_permanent_failure",
                    extra={"error_type": type(exc).__name__, "sqlstate": exc.sqlstate},
                )
                raise AgentError("DB_UNAVAILABLE", "本地查询失败。", 503, False) from None
        raise AgentError("DB_UNAVAILABLE", "本地数据库暂时不可用。", 503, True)

    @traced("snapshot.validate", as_type="guardrail")
    async def snapshot(self, batch_id=None):
        # 阶段3/5/6：所有市场查询先绑定有效发布批次，不能仅凭 wallet_metrics 有行就查询。
        if batch_id:
            where = "b.batch_id=%(batch_id)s"
        else:
            where = "b.batch_id=(SELECT batch_id FROM smart_money.active_snapshot WHERE singleton)"
        rows = await self.select(
            "SELECT b.*, "
            "(b.as_of<=now()) AS not_future, "
            "(b.as_of<=now() AND b.as_of>=now()-make_interval(hours => %(max_age)s)) AS fresh "
            "FROM smart_money.data_batches b WHERE " + where,
            {"batch_id": batch_id, "max_age": self.db.settings.data_max_age_hours},
        )
        if not rows or rows[0]["status"] != "published" or rows[0]["revoked"]:
            logger.info("snapshot_rejected code=DATA_NOT_READY")
            raise AgentError("DATA_NOT_READY", "没有安全可用的数据快照，无法确定。", 503, True)
        if not rows[0]["not_future"]:
            logger.info("snapshot_rejected code=DATA_STALE reason=future_timestamp")
            raise AgentError("DATA_STALE", "数据快照时间异常，无法确定当前表现。", 503, True)
        if self.db.settings.snapshot_freshness_check_enabled and not rows[0]["fresh"]:
            logger.info("snapshot_rejected code=DATA_STALE")
            raise AgentError("DATA_STALE", "数据快照已过期，无法确定当前表现。", 503, True)
        logger.debug("snapshot_validated batch_id=%s", rows[0]["batch_id"])
        return rows[0]

    async def query(self, tool_id, scope):
        """授权工具映射固定参数化模板；不执行模型生成的 SQL。"""
        if tool_id not in self.templates:
            raise Forbidden("UNREGISTERED_SQL_TEMPLATE")
        snapshot = await self.snapshot(scope.batch_id)
        params = {
            "batch_id": scope.batch_id,
            "window_days": scope.window_days,
            "wallet_address": scope.wallet_address,
            "limit": scope.limit,
            "per_metric_limit": scope.per_metric_limit,
            "minimum_closes": self.db.settings.minimum_closes,
            "feature_version": snapshot["feature_version"],
            "style": "short_term"
            if scope.scenario == "similar_short"
            else "long"
            if scope.scenario == "similar_long"
            else "steady",
            "candidate_ids": list(scope.candidate_ids),
            "target_wallet": scope.target_wallet,
            "rag_mode": self.rag_mode,
            "candidate_limit": self.db.settings.rag_candidate_limit,
            "min_pnl": scope.filters.get("min_pnl"),
            "min_win_rate": scope.filters.get("min_win_rate"),
            "min_trades": scope.filters.get("min_trades"),
        }
        if tool_id == "rerank_existing":
            params["wallet_address"] = scope.target_wallet
        if tool_id == "similar_wallets" and self.rag_mode == "optimized":
            params.update(
                candidate_limit=self.db.settings.rag_candidate_limit,
                min_cosine_similarity=self.db.settings.rag_min_cosine_similarity,
            )
        if tool_id in {"similar_wallets", "multi_view_wallets", "metric_nearest_wallets"}:
            # Similar queries require a defined four-metric target vector in this immutable batch/window.
            with observe(
                "retrieval.target_vector",
                as_type="retriever",
                metadata={
                    "batch_id": scope.batch_id,
                    "window_days": scope.window_days,
                    "similarity_version": "performance4-log-z-cosine-v1",
                    "dimensions": 4,
                },
            ) as span:
                target_sql = self.metrics4_ctes + " SELECT 1 FROM target"
                if tool_id == "metric_nearest_wallets":
                    target_sql = ("SELECT 1 FROM smart_money.wallet_metrics WHERE batch_id=%(batch_id)s "
                                  "AND window_days=%(window_days)s AND wallet_address=%(wallet_address)s "
                                  "AND eligible AND NOT is_blocked")
                target = await self.select(target_sql, params)
                span.update(output={"vector_exists": bool(target)})
                if not target:
                    if tool_id == "metric_nearest_wallets":
                        raise AgentError("NO_DATA", "目标钱包在当前30天快照中没有可用指标记录。", 200)
                    raise AgentError("VECTOR_NOT_FOUND", "该钱包缺少可用的四项指标向量（指标缺失或标准化后为零向量）。", 200)
        logger.info(
            "sql_query_started request_id=%s tool=%s template=%s batch_id=%s window_days=%s limit=%s",
            scope.request_id,
            tool_id,
            "profile.sql" if scope.scenario == "wallet_profile" else self.template_names[tool_id],
            scope.batch_id,
            scope.window_days,
            scope.limit,
        )
        comparison_strategies = {
            "multi_view_wallets": "independent_view_retrieval" if self.rag_mode == "optimized" else "shared_four_metric_candidates",
            "metric_nearest_wallets": "metric_boundary_retrieval" if self.rag_mode == "optimized" else "full_metric_scan",
            "max_diverse_wallets": "bounded_exact_diversity" if self.rag_mode == "optimized" else "exhaustive_triples",
        }
        retrieval_tool = tool_id == "similar_wallets" or tool_id in comparison_strategies
        # select 使用 reader 连接池实际执行；日志不输出 SQL 参数中的钱包地址或结果行。
        with observe(
            "retrieval." + self.rag_mode if retrieval_tool else "database.tool_query",
            as_type="retriever" if retrieval_tool else "span",
            input={"tool_id": tool_id, "window_days": scope.window_days, "limit": scope.limit},
            metadata={
                "batch_id": scope.batch_id,
                "feature_version": snapshot["feature_version"],
                "strategy": (
                    "metrics4_query_union_cosine_filter"
                    if self.rag_mode == "optimized"
                    else "metrics4_exact_cosine"
                )
                if tool_id == "similar_wallets"
                else comparison_strategies.get(tool_id, "sql"),
                "rag_mode": self.rag_mode,
                "template": self.template_names[tool_id],
                "target_wallet": scope.wallet_address,
            },
        ) as span:
            template = self.profile_template if scope.scenario == "wallet_profile" else self.templates[tool_id]
            rows = await self.select(template, params)
            span.update(output={"returned_count": len(rows)})
            if rows and rows[0].get("retrieval_diagnostics"):
                span.update(metadata={"diagnostics": rows[0]["retrieval_diagnostics"]})
            if rows and rows[0].get("comparison_diagnostics"):
                span.update(metadata={"comparison_diagnostics": rows[0]["comparison_diagnostics"]})
        if tool_id == "rerank_existing" and {r["wallet_address"] for r in rows} != set(scope.candidate_ids):
            raise AgentError("DATA_NOT_READY", "原候选证据不再完整，不能扩大或替换候选。", 503)
        logger.info(
            "sql_query_completed request_id=%s tool=%s row_count=%s",
            scope.request_id,
            tool_id,
            len(rows),
        )
        return rows

    @traced("diversity.pool", as_type="retriever")
    async def diversity_pool(self, batch_id):
        # Same immutable financial pool as diverse.sql, BEFORE checking vector availability.
        await self.snapshot(batch_id)
        rows = await self.select(
            "SELECT wallet_address::text AS wallet_address FROM smart_money.wallet_metrics "
            "WHERE batch_id=%(batch_id)s AND window_days=30 AND eligible AND NOT is_blocked "
            "ORDER BY realized_pnl_sol DESC,wallet_address LIMIT 20",
            {"batch_id": batch_id},
        )
        return tuple(row["wallet_address"] for row in rows)

    @traced("retrieval.target_metrics", as_type="retriever")
    async def target_metrics(self, scope):
        # Part of the authorized similar_wallets capability, fixed to its target/window.
        if scope.scenario not in {"similar_short", "similar_long", "similar_multi_view", "similar_per_metric"} or not scope.wallet_address:
            raise Forbidden("TARGET_SCOPE_INVALID")
        await self.snapshot(scope.batch_id)
        target_sql = self.metrics4_ctes + " SELECT * FROM target"
        if scope.scenario == "similar_per_metric":
            target_sql = ("SELECT m.*,realized_pnl_sol::text AS pnl_sol,roi::text AS roi_text,win_rate::text AS win_rate_text,"
                          "batch_id::text||':'||wallet_address||':'||window_days::text AS evidence_id "
                          "FROM smart_money.wallet_metrics m WHERE batch_id=%(batch_id)s AND window_days=%(window_days)s "
                          "AND wallet_address=%(wallet_address)s AND eligible AND NOT is_blocked")
        return await self.select(
            target_sql,
            {
                "batch_id": scope.batch_id,
                "wallet_address": scope.wallet_address,
                "window_days": scope.window_days,
                "minimum_closes": self.db.settings.minimum_closes,
            },
        )

    @traced("rag.context", as_type="chain")
    async def rag_claims(self, scope, rows):
        """Compute bounded evidence only for the candidates actually returned.

        No model receives arbitrary SQL or source prose; financial arithmetic and
        group predicates stay in SQL, under the original snapshot and version.
        """
        snapshot = await self.snapshot(scope.batch_id)
        return await self.select(
            self.rag_context_template,
            {
                "batch_id": scope.batch_id,
                "window_days": scope.window_days,
                "feature_version": snapshot["feature_version"],
                "candidate_ids": [r["wallet_address"] for r in rows],
                "scenario": scope.scenario,
                "rag_mode": self.rag_mode,
                "target_wallet": scope.wallet_address,
            },
        )


class Sessions:
    def __init__(self, db):
        self.db = db

    @asynccontextmanager
    async def lock(self, principal, request):
        """阶段7：同一连接持有会话锁与请求锁，防止重复执行及跨会话竞态。"""
        # Hold both keys on the SAME connection until the result is committed. Session
        # serialization alone cannot stop one request UUID racing across two sessions.
        keys = [
            "smart_money:session:" + str(request.session_id),
            "smart_money:request:" + str(request.request_id),
        ]
        async with self.db.session.connection() as conn:
            held = []
            try:
                for key in keys:
                    acquired = await (
                        await conn.execute(
                            "SELECT pg_try_advisory_lock(hashtextextended(%s,0)) AS ok", (key,)
                        )
                    ).fetchone()
                    if not acquired["ok"]:
                        raise AgentError("SESSION_BUSY", "该会话或请求正在处理，请稍后重试。", 409, True, 1)
                    held.append(key)
                await conn.execute(
                    "INSERT INTO smart_money.chat_sessions(session_id,principal_id) VALUES(%s,%s) "
                    "ON CONFLICT(session_id) DO NOTHING",
                    (request.session_id, principal),
                )
                owner = await (
                    await conn.execute(
                        "SELECT principal_id,expires_at>now() AS valid FROM smart_money.chat_sessions WHERE session_id=%s",
                        (request.session_id,),
                    )
                ).fetchone()
                if owner["principal_id"] != principal or not owner["valid"]:
                    raise Forbidden("SESSION_OWNER")
                yield conn
            finally:
                try:
                    for key in reversed(held):
                        await conn.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))", (key,))
                except BaseException:
                    # Never return a connection with session-level advisory locks to
                    # the pool after cancellation or a failed unlock.
                    await conn.close()
                    raise

    async def begin(self, conn, principal, request):
        """同 ID 同内容可重放；恢复未完成请求时更换 token，不重置原始时间预算。"""
        payload = request.model_dump(mode="json")
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        existing = await (
            await conn.execute(
                "SELECT l.*,s.principal_id FROM smart_money.conversation_logs l "
                "JOIN smart_money.chat_sessions s USING(session_id) WHERE l.request_id=%s",
                (request.request_id,),
            )
        ).fetchone()
        if existing:
            if existing["principal_id"] != principal or existing["session_id"] != request.session_id:
                raise Forbidden("REQUEST_OWNER")
            if existing["request_hash"] != digest:
                raise AgentError("IDEMPOTENCY_CONFLICT", "同一请求ID的内容不一致。", 409)
            if existing["status"] in {"completed", "failed"} and existing["response_payload"]:
                return existing, None
            if existing["attempt_count"] >= 3:
                raise AgentError("REQUEST_TIMEOUT", "恢复次数已达上限，请提交新请求。", 504)
        token = uuid4()
        if existing:
            logger.info("session_request_recovered request_id=%s", request.request_id)
            await conn.execute(
                "UPDATE smart_money.conversation_logs SET execution_token=%s,attempt_count=attempt_count+1,status='running',completed_at=NULL WHERE request_id=%s",
                (token, request.request_id),
            )
            row = existing
        else:
            row = await (
                await conn.execute(
                    "INSERT INTO smart_money.conversation_logs "
                    "(request_id,session_id,request_hash,turn_no,status,execution_token) "
                    "SELECT %s,%s,%s,coalesce(max(turn_no),0)+1,'running',%s FROM smart_money.conversation_logs WHERE session_id=%s RETURNING *",
                    (request.request_id, request.session_id, digest, token, request.session_id),
                )
            ).fetchone()
        return row, token

    async def recent(self, conn, session_id):
        return await (
            await conn.execute(
                "SELECT request_id,context_summary FROM smart_money.conversation_logs "
                "WHERE session_id=%s AND status='completed' ORDER BY turn_no DESC LIMIT 5",
                (session_id,),
            )
        ).fetchall()

    async def source(self, conn, principal, session_id, request_id):
        """Q5 只接受同用户同会话已完成的相似结果，候选来自已保存响应。"""
        row = await (
            await conn.execute(
                "SELECT l.*,s.principal_id FROM smart_money.conversation_logs l JOIN smart_money.chat_sessions s USING(session_id) "
                "WHERE l.request_id=%s",
                (request_id,),
            )
        ).fetchone()
        if not row or row["session_id"] != session_id or row["principal_id"] != principal:
            raise Forbidden("CANDIDATE_OWNER")
        summary = row["context_summary"]
        if row["status"] != "completed" or summary.get("scenario") not in {
            "similar_short",
            "similar_steady",
            "similar_long",
        }:
            raise AgentError("NEEDS_CLARIFICATION", "请先查找或明确要排序的相似钱包结果。", 200)
        payload = row["response_payload"]
        if not isinstance(payload, dict) or payload.get("status") not in {"ok", "partial", "no_data"}:
            raise Forbidden("SOURCE_RESPONSE_INVALID")
        # A completed source can legitimately have no candidate vector/data. Such
        # an outcome grants no candidates; Q5 must return NO_DATA, not invent a list.
        if (
            payload.get("status") == "no_data"
            and payload.get("code") in {"NO_DATA", "VECTOR_NOT_FOUND"}
            and payload.get("data") is None
        ):
            return row, summary, ()
        if payload.get("scenario") != summary["scenario"] or payload.get("intent") != "similar_wallet":
            raise Forbidden("SOURCE_RESPONSE_INVALID")
        data = payload.get("data")
        if not isinstance(data, dict) or data.get("kind") != "similar_wallets":
            raise Forbidden("SOURCE_RESPONSE_INVALID")
        if (payload.get("meta") or {}).get("similarity_version") != "performance4-log-z-cosine-v1":
            raise AgentError("NEEDS_CLARIFICATION", "相似查询计算版本已更新，请先重新查找相似钱包。", 200)
        items = data.get("items")
        if not isinstance(items, list) or len(items) > 5 or any(not isinstance(item, dict) for item in items):
            raise Forbidden("CANDIDATE_LIST_INVALID")
        ids = tuple(item.get("wallet_address") for item in items)
        try:
            for address in ids:
                validate_address(address)
        except (ValueError, TypeError):
            raise Forbidden("CANDIDATE_LIST_INVALID") from None
        if len(set(ids)) != len(ids):
            raise Forbidden("CANDIDATE_LIST_INVALID")
        meta = payload.get("meta") or {}
        if meta.get("batch_id") != str(row["batch_id"]) or meta.get("window_days") != summary.get(
            "window_days"
        ):
            raise Forbidden("SOURCE_BATCH_MISMATCH")
        return row, summary, ids

    async def diversity_source(self, conn, principal, session_id, request_id):
        row = await (
            await conn.execute(
                "SELECT l.*,s.principal_id FROM smart_money.conversation_logs l "
                "JOIN smart_money.chat_sessions s USING(session_id) WHERE l.request_id=%s",
                (request_id,),
            )
        ).fetchone()
        if not row or row["session_id"] != session_id or row["principal_id"] != principal:
            raise Forbidden("SOURCE_POOL_OWNER")
        summary, payload = row["context_summary"], row["response_payload"]
        if row["status"] != "completed" or summary.get("scenario") != "diverse_wallets":
            raise AgentError("NEEDS_CLARIFICATION", "请先在当前会话完成Q6差异化钱包查询。", 200)
        if (
            not isinstance(payload, dict)
            or payload.get("scenario") != "diverse_wallets"
            or payload.get("intent") != "similar_wallet"
            or payload.get("status") not in {"ok", "partial", "no_data"}
        ):
            raise Forbidden("SOURCE_POOL_RESPONSE_INVALID")
        meta = payload.get("meta") or {}
        if (
            summary.get("window_days") != 30
            or meta.get("window_days") != 30
            or meta.get("batch_id") != str(row["batch_id"])
        ):
            raise Forbidden("SOURCE_POOL_BATCH_INVALID")
        ids = summary.get("pool_wallets")
        if summary.get("pool_policy") != "profit-top20-30d-v1" or not isinstance(ids, list):
            raise AgentError("NEEDS_CLARIFICATION", "该Q6没有保留完整候选池，请重新执行Q6。", 200)
        if len(ids) > 20:
            raise Forbidden("SOURCE_POOL_INVALID")
        try:
            for address in ids:
                validate_address(address)
            if len(set(ids)) != len(ids):
                raise ValueError("duplicate")
        except (ValueError, TypeError):
            raise Forbidden("SOURCE_POOL_INVALID") from None
        if meta.get("candidate_pool_count") != len(ids):
            raise Forbidden("SOURCE_POOL_COUNT_INVALID")
        return row, tuple(ids)

    async def bind_context(self, conn, request_id, token, scope):
        summary = {
            "intent": scope.intent,
            "scenario": scope.scenario,
            "wallet_ref": scope.wallet_address,
            "window_days": scope.window_days,
            "source_request_id": scope.candidate_set_ref,
            "target_wallet": scope.target_wallet or scope.wallet_address,
        }
        if scope.scenario == "diverse_wallets":
            summary.update(pool_wallets=list(scope.candidate_ids), pool_policy="profit-top20-30d-v1")
        result = await conn.execute(
            "UPDATE smart_money.conversation_logs SET batch_id=%s,intent=%s,context_summary=%s "
            "WHERE request_id=%s AND execution_token=%s",
            (scope.batch_id, scope.intent, Jsonb(summary), request_id, token),
        )
        if result.rowcount != 1:
            raise AgentError("DB_UNAVAILABLE", "请求执行状态已变化，不能继续提交。", 503, True)

    async def finish(self, conn, request_id, token, response):
        # token 条件拦截旧 worker 迟到写入；不能只凭 request_id 覆盖恢复后的响应。
        # Fencing prevents a recovered worker from accepting a late submission from its predecessor.
        result = await conn.execute(
            "UPDATE smart_money.conversation_logs SET response_payload=%s,status=%s,error_code=%s,completed_at=now() "
            "WHERE request_id=%s AND execution_token=%s AND status=%s",
            (
                Jsonb(response),
                "failed" if response["status"] == "error" else "completed",
                response["code"],
                request_id,
                token,
                "running",
            ),
        )
        if result.rowcount != 1:
            logger.info("session_finish_rejected request_id=%s", request_id)
            raise AgentError("DB_UNAVAILABLE", "最终响应持久化失败。", 503, True)
        logger.info("session_response_saved request_id=%s code=%s", request_id, response["code"])


class RateLimiter:
    def __init__(self, db):
        self.db = db

    async def check(self, principal, ip):
        # Shared PostgreSQL counters remain atomic across multiple API processes; no XFF trust.
        for kind, key, limit in [
            ("principal", principal, self.db.settings.principal_rate_per_minute),
            ("ip", ip, self.db.settings.ip_rate_per_minute),
        ]:
            digest = hashlib.sha256(key.encode()).hexdigest()
            async with self.db.session.connection() as conn:
                row = await (
                    await conn.execute(
                        "INSERT INTO smart_money.smart_money_rate_limits(kind,key_hash,minute,used) "
                        "VALUES(%s,%s,date_trunc('minute',now()),1) ON CONFLICT(kind,key_hash,minute) "
                        "DO UPDATE SET used=smart_money_rate_limits.used+1 RETURNING used",
                        (kind, digest),
                    )
                ).fetchone()
            if row["used"] > limit:
                raise AgentError("RATE_LIMITED", "请求过于频繁，请稍后重试。", 429, True, 60)
