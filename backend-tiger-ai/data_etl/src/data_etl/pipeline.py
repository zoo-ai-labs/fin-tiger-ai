"""Fetch completely, validate, then atomically publish an immutable snapshot."""

import asyncio
import hashlib
import json
import logging
from datetime import datetime, timezone
from importlib.resources import files
from uuid import uuid4
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from data_etl.models import WalletAggregate
from data_etl.providers.base import SourceError

logger = logging.getLogger(__name__)


class Pipeline:
    def __init__(self, settings, provider):
        self.settings, self.provider = settings, provider

    async def run(self, as_of: datetime | None = None):
        """阶段3：完整抓取/校验 → 单事务写指标与向量 → 发布并切换快照。"""
        if not self.settings.sync_enabled:
            raise SourceError("ETL synchronization disabled by ETL_SYNC_ENABLED")
        async with await psycopg.AsyncConnection.connect(
            self.settings.database_dsn.get_secret_value(), connect_timeout=5
        ) as conn:
            await self._check_freeze(conn)
        as_of = as_of or datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        if (
            as_of.tzinfo is None
            or as_of.utcoffset().total_seconds() != 0
            or any([as_of.hour, as_of.minute, as_of.second, as_of.microsecond])
        ):
            raise ValueError("as_of must be midnight UTC")
        async with asyncio.timeout(self.settings.batch_timeout):
            logger.info("etl_started source=%s as_of=%s", self.provider.source, as_of.isoformat())
            try:
                rows, execution_id = await self._fetch(as_of)
                logger.info("etl_source_validated source=%s row_count=%s", self.provider.source, len(rows))
                return await self._publish(as_of, rows, execution_id)
            except Exception as exc:
                # 异常内容可能含 SQL/DSN；只记录异常类，事务上下文负责回滚。
                logger.info("etl_failed source=%s error_type=%s", self.provider.source, type(exc).__name__)
                raise

    @staticmethod
    async def _check_freeze(conn):
        # Legacy installations work until the explicit evaluation migration is applied.
        found = await (await conn.execute("SELECT to_regclass('smart_money.eval_freeze')")).fetchone()
        exists = next(iter(found.values())) if isinstance(found, dict) else found[0]
        if exists:
            row = await (await conn.execute("SELECT enabled FROM smart_money.eval_freeze WHERE singleton")).fetchone()
            enabled = next(iter(row.values())) if isinstance(row, dict) else row[0] if row else False
            if enabled:
                raise SourceError("ETL publication frozen for evaluation; unfreeze explicitly to resume")

    async def _fetch(self, as_of):
        execution_id = await self.provider.execute_query("wallet_metrics", as_of)
        while True:
            status = await self.provider.get_status(execution_id)
            if status == "completed":
                break
            if status != "running":
                raise SourceError("unexpected execution state")
            await asyncio.sleep(1)
        cursor, seen_cursors, rows, expected = None, set(), [], None
        for _ in range(self.settings.max_pages):
            page = await self.provider.get_results(execution_id, cursor, self.settings.page_size)
            if not page.complete or page.execution_id != execution_id or page.as_of != as_of:
                raise SourceError("source contract mismatch")
            if expected is not None and expected != page.total_rows:
                raise SourceError("row count changed during pagination")
            expected = page.total_rows
            rows.extend(WalletAggregate.model_validate(r) for r in page.rows)
            if page.next_cursor is None:
                break
            if page.next_cursor in seen_cursors or page.next_cursor == cursor:
                raise SourceError("pagination loop")
            seen_cursors.add(page.next_cursor)
            cursor = page.next_cursor
        else:
            raise SourceError("pagination budget exhausted")
        if not rows or len(rows) != expected:
            raise SourceError("incomplete or empty snapshot")
        keys = [(r.wallet_address, r.window_days) for r in rows]
        if len(keys) != len(set(keys)):
            raise SourceError("duplicate metric key")
        return rows, execution_id

    async def _publish(self, as_of, rows, execution_id):
        source_hash = hashlib.sha256(
            json.dumps(
                {
                    "rows": [r.model_dump(mode="json") for r in rows],
                    "metric_version": self.settings.metric_version,
                    "feature_version": self.settings.feature_version,
                    "source_sql_hash": self.settings.dune_sql_hash,
                    "transform_hash": hashlib.sha256(
                        (
                            files("data_etl").joinpath("sql/build_vectors.sql").read_text()
                            + files("data_etl").joinpath("sql/persist_scaler.sql").read_text()
                            + files("data_etl").joinpath("sql/validate_features.sql").read_text()
                        ).encode()
                    ).hexdigest(),
                },
                sort_keys=True,
            ).encode()
        ).hexdigest()
        batch_id = uuid4()
        # The writer owns only market tables; the whole publish transaction rolls back on failure.
        async with await psycopg.AsyncConnection.connect(
            self.settings.database_dsn.get_secret_value(),
            row_factory=dict_row,
            connect_timeout=5,
            options="-c search_path=pg_catalog,smart_money,public",
        ) as conn:
            async with conn.transaction():
                # 共享数据库内为本产品发布锁加命名空间，避免与其他应用的锁键混用。
                await conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended('smart_money:etl_publish',0))"
                )
                await self._check_freeze(conn)
                old = await (
                    await conn.execute(
                        "SELECT batch_id,status FROM smart_money.data_batches "
                        "WHERE source=%s AND as_of=%s AND source_hash=%s",
                        (self.provider.source, as_of, source_hash),
                    )
                ).fetchone()
                if old:
                    if old["status"] != "published":
                        raise SourceError("existing snapshot not publishable")
                    logger.info(
                        "snapshot_reused batch_id=%s source=%s", old["batch_id"], self.provider.source
                    )
                    return str(old["batch_id"])
                await conn.execute(
                    "INSERT INTO smart_money.data_batches "
                    "(batch_id,source,as_of,source_watermark,source_executions,metric_version,feature_version,source_hash,status) "
                    "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'loading')",
                    (
                        batch_id,
                        self.provider.source,
                        as_of,
                        as_of,
                        Jsonb(
                            [
                                {
                                    "query_key": "wallet_metrics",
                                    "execution_id": execution_id,
                                    "sql_hash": self.settings.dune_sql_hash or "synthetic-fixture",
                                }
                            ]
                        ),
                        self.settings.metric_version,
                        self.settings.feature_version,
                        source_hash,
                    ),
                )
                async with conn.cursor() as cur:
                    for row in rows:
                        await cur.execute(
                            "INSERT INTO smart_money.wallet_metrics "
                            "(batch_id,wallet_address,window_days,realized_pnl_sol,invested_capital_sol,"
                            "winning_closes,losing_closes,breakeven_closes,trade_count,token_count,active_days,"
                            "labels,features,data_coverage,eligible,exclusion_reasons) "
                            "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                            (
                                batch_id,
                                row.wallet_address,
                                row.window_days,
                                row.realized_pnl_sol,
                                row.invested_capital_sol,
                                row.winning_closes,
                                row.losing_closes,
                                row.breakeven_closes,
                                row.trade_count,
                                row.token_count,
                                row.active_days,
                                Jsonb({k: v.model_dump(mode="json") for k, v in row.labels.items()}),
                                Jsonb(row.features.model_dump(mode="json")),
                                row.data_coverage,
                                row.eligible,
                                row.exclusion_reasons,
                            ),
                        )
                params = {
                    "batch_id": batch_id,
                    "feature_version": self.settings.feature_version,
                    "source": self.provider.source,
                }
                quality = await (
                    await conn.execute(
                        files("data_etl").joinpath("sql/validate_features.sql").read_text(), params
                    )
                ).fetchone()
                if quality["invalid_rows"]:
                    raise SourceError("inconsistent source feature evidence")
                # 指标、向量、标准化参数、批次状态和指针在同一事务中；任一步失败整体回滚。
                await conn.execute(files("data_etl").joinpath("sql/build_vectors.sql").read_text(), params)
                await conn.execute(files("data_etl").joinpath("sql/persist_scaler.sql").read_text(), params)
                report = (
                    await (
                        await conn.execute(files("data_etl").joinpath("sql/quality.sql").read_text(), params)
                    ).fetchone()
                )["report"]
                if not report["eligible_rows"]:
                    raise SourceError("no eligible metrics")
                await conn.execute(
                    "UPDATE smart_money.data_batches SET status='validated',quality_report=quality_report||%s WHERE batch_id=%s",
                    (Jsonb(report), batch_id),
                )
                await conn.execute(
                    "UPDATE smart_money.data_batches SET status='published',published_at=now() WHERE batch_id=%s",
                    (batch_id,),
                )
                await conn.execute(
                    "INSERT INTO smart_money.active_snapshot(singleton,batch_id) VALUES(true,%s) "
                    "ON CONFLICT(singleton) DO UPDATE SET batch_id=excluded.batch_id,updated_at=now()",
                    (batch_id,),
                )
        logger.info("snapshot_published batch_id=%s source=%s", batch_id, self.provider.source)
        return str(batch_id)
