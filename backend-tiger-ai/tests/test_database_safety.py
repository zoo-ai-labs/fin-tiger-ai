"""阶段3（11.5.1）：数据库权限与不可变快照。
阅读链路：bootstrap → 002_roles.sql → database["role"] → PostgreSQL 权限检查；
接口链路：chat → ChatService → Repository/Sessions/Audit → 数据库约束。
故意写入越权数据并断言失败，验证的是数据库拒绝，而非模型口头拒绝。
"""

import logging
from uuid import uuid4
import pytest
import psycopg


@pytest.mark.parametrize(
    "role,statement",
    [
        ("reader", "UPDATE smart_money.wallet_metrics SET trade_count=0"),
        ("reader", "SELECT * FROM smart_money.conversation_logs"),
        ("reader", "CREATE TABLE smart_money.evil(id int)"),
        ("session", "UPDATE smart_money.wallet_metrics SET trade_count=0"),
        ("etl", "SELECT * FROM smart_money.chat_sessions"),
        ("eval", "SELECT * FROM smart_money.conversation_logs"),
    ],
)
async def test_real_database_roles_enforce_boundaries(database, role, statement):
    async with await psycopg.AsyncConnection.connect(database["role"](role), autocommit=True) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await conn.execute(statement)


async def test_session_context_contains_only_control_fields(client, chat, wallets, database):
    sid = uuid4()
    r = (await chat(client, f"帮我找5个和{wallets[0]}交易风格接近的钱包", sid)).json()
    assert r["code"] == "OK", r
    async with await psycopg.AsyncConnection.connect(database["admin"]) as conn:
        summary = (
            await (
                await conn.execute(
                    "SELECT context_summary FROM smart_money.conversation_logs WHERE session_id=%s", (sid,)
                )
            ).fetchone()
        )[0]
        assert (await (await conn.execute("SELECT to_regnamespace('agent_checkpoint')")).fetchone())[
            0
        ] is None
    assert set(summary) <= {
        "intent",
        "scenario",
        "wallet_ref",
        "window_days",
        "source_request_id",
        "target_wallet",
    }
    assert not {"messages", "rows", "behavior_vector", "pnl_sol"} & set(summary)
    assert not hasattr(client.app.state.db, "checkpoint")


async def test_revoked_snapshot_invalidates_cached_response(client, chat, database):
    sid, rid = uuid4(), uuid4()
    q = "最近30天收益最好的5个交易高手是谁？"
    assert (await chat(client, q, sid, rid)).status_code == 200
    async with await psycopg.AsyncConnection.connect(database["admin"], autocommit=True) as conn:
        await conn.execute(
            "UPDATE smart_money.data_batches SET revoked=true WHERE batch_id=%s", (database["batch"],)
        )
        try:
            r = await chat(client, q, sid, rid)
            assert r.status_code == 503 and r.json()["code"] == "DATA_NOT_READY"
        finally:
            await conn.execute(
                "UPDATE smart_money.data_batches SET revoked=false WHERE batch_id=%s", (database["batch"],)
            )


async def test_logs_redacted_and_audit_persisted(client, chat, database, wallets, caplog):
    caplog.set_level(logging.INFO)
    sid, rid = uuid4(), uuid4()
    secret = "sensitive-user-marker"
    await chat(client, f"{wallets[0]}表现怎么样？ {secret}", sid, rid)
    await client.app.state.audit.queue.join()
    # 控制台新增链路日志与持久化审计都不得回显用户文本或钱包。
    assert secret not in caplog.text and wallets[0] not in caplog.text
    for event in ("route_scope_bound", "tool_authorized", "sql_query_completed", "session_response_saved"):
        assert event in caplog.text
    async with await psycopg.AsyncConnection.connect(database["admin"]) as conn:
        row = await (
            await conn.execute(
                "SELECT input_text,context_summary FROM smart_money.conversation_logs WHERE request_id=%s",
                (rid,),
            )
        ).fetchone()
        assert row[0] == "[redacted]" and secret not in str(row[1])
        logs = await (
            await conn.execute("SELECT details FROM smart_money.application_logs WHERE request_id=%s", (rid,))
        ).fetchall()
        assert logs and all(secret not in str(x) for x in logs)


async def test_published_evidence_cannot_be_rewritten_even_by_etl(database):
    async with await psycopg.AsyncConnection.connect(database["role"]("etl"), autocommit=True) as conn:
        with pytest.raises(psycopg.errors.CheckViolation):
            await conn.execute(
                "UPDATE smart_money.wallet_metrics SET realized_pnl_sol=999 WHERE batch_id=%s",
                (database["batch"],),
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            await conn.execute(
                "UPDATE smart_money.data_batches SET metric_version='spoofed' WHERE batch_id=%s",
                (database["batch"],),
            )
