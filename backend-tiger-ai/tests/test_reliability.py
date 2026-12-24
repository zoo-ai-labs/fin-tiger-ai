"""阶段7（11.5.1）：并发、幂等、超时恢复和持久化故障。
阅读链路：ChatService.handle → Sessions.lock/begin → Router/Agent
→ Sessions.finish；审计链路：Audit.emit → _deliver 或 _spool/_replay。
通过受控暂停/故障注入验证恢复，Q5 在新批次发布后仍使用原批次候选。
"""

import asyncio
from uuid import uuid4
import psycopg
import pytest
from smart_money_agent.errors import AgentError, Forbidden
from smart_money_agent.models import ChatRequest
from smart_money_agent.observability import Audit, MAX_SPOOL_TOTAL
from fixture_data import RegressionDuneProvider as MockDuneProvider
from data_etl.pipeline import Pipeline
from data_etl.settings import EtlSettings


class PausingAgent:
    def __init__(self):
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def ainvoke(self, *args, **kwargs):
        self.entered.set()
        await self.release.wait()
        raise AgentError("DATA_NOT_READY", "controlled test boundary", 503)


async def test_concurrent_session_and_request_are_serialized(client, chat):
    service = client.app.state.service
    graph = PausingAgent()
    original = service.agent
    service.agent = graph
    sid, rid = uuid4(), uuid4()
    task = asyncio.create_task(chat(client, "最近30天收益最好的5个高手是谁？", sid, rid))
    await asyncio.wait_for(graph.entered.wait(), 2)
    try:
        same_session = await chat(client, "最近180天收益最好的5个高手是谁？", sid)
        same_request = await chat(client, "最近30天收益最好的5个高手是谁？", uuid4(), rid)
        assert same_session.status_code == same_request.status_code == 409
        assert same_request.json()["code"] == "SESSION_BUSY"
    finally:
        graph.release.set()
        await task
        service.agent = original
    # The lock is released even when agent execution fails.
    assert (await chat(client, "最近30天收益最好的5个高手是谁？", sid)).status_code == 200


class BrokenAgent:
    def __init__(self, error):
        self.error = error

    async def ainvoke(self, *args, **kwargs):
        raise self.error


@pytest.mark.parametrize(
    "error,code,status",
    [
        (TypeError("sensitive programmer detail"), "INTERNAL_ERROR", 500),
        (psycopg.OperationalError("password=secret"), "DB_UNAVAILABLE", 503),
    ],
)
async def test_agent_errors_classified_without_leaking_details(client, chat, error, code, status):
    client.app.state.service.agent = BrokenAgent(error)
    out = await chat(client, "最近30天收益最好的5个高手是谁？")
    assert out.status_code == status and out.json()["code"] == code
    assert "sensitive" not in out.text and "secret" not in out.text


async def test_final_response_is_not_successful_when_durability_fails(client, chat, monkeypatch):
    async def cannot_finish(*args, **kwargs):
        raise psycopg.OperationalError("do not expose connection details")

    monkeypatch.setattr(client.app.state.service.sessions, "finish", cannot_finish)
    out = await chat(client, "最近30天收益最好的5个高手是谁？")
    assert out.status_code == 503 and out.json()["code"] == "DB_UNAVAILABLE"
    assert out.json()["data"] is None and "connection details" not in out.text


async def test_recovery_fencing_rejects_late_worker_and_keeps_original_batch(client, database):
    request = ChatRequest(request_id=uuid4(), session_id=uuid4(), message="最近30天收益最好的5个高手是谁？")
    sessions = client.app.state.service.sessions
    async with sessions.lock("alice", request) as conn:
        row, old_token = await sessions.begin(conn, "alice", request)
        await conn.execute(
            "UPDATE smart_money.conversation_logs SET batch_id=%s WHERE request_id=%s",
            (database["batch"], request.request_id),
        )
    async with sessions.lock("alice", request) as conn:
        row, new_token = await sessions.begin(conn, "alice", request)
        assert str(row["batch_id"]) == database["batch"] and old_token != new_token
        with pytest.raises(AgentError):
            await sessions.finish(
                conn, request.request_id, old_token, {"status": "error", "code": "REQUEST_TIMEOUT"}
            )
        await sessions.finish(
            conn, request.request_id, new_token, {"status": "error", "code": "REQUEST_TIMEOUT"}
        )


async def test_expired_request_does_not_get_a_fresh_total_budget(client, chat, database):
    sid, rid = uuid4(), uuid4()
    request = ChatRequest(request_id=rid, session_id=sid, message="最近30天收益最好的5个高手是谁？")
    async with client.app.state.service.sessions.lock("alice", request) as conn:
        await client.app.state.service.sessions.begin(conn, "alice", request)
    async with await psycopg.AsyncConnection.connect(database["admin"], autocommit=True) as conn:
        await conn.execute(
            "UPDATE smart_money.conversation_logs SET created_at=now()-interval '2 minutes' WHERE request_id=%s",
            (rid,),
        )
    result = await chat(client, request.message, sid, rid)
    assert result.status_code == 504 and result.json()["code"] == "REQUEST_TIMEOUT"


async def test_candidate_source_rejects_other_owner_or_session(client, chat, wallets):
    sid, rid = uuid4(), uuid4()
    out = await chat(client, f"帮我找5个和{wallets[0]}这个短线高手风格相似的钱包", sid, rid)
    assert out.json()["code"] == "OK"
    sessions = client.app.state.service.sessions
    async with client.app.state.db.session.connection() as conn:
        with pytest.raises(Forbidden):
            await sessions.source(conn, "bob", sid, rid)
        with pytest.raises(Forbidden):
            await sessions.source(conn, "alice", uuid4(), rid)


async def test_q5_keeps_source_wallets_and_snapshot_after_new_publication(client, chat, wallets, database):
    sid = uuid4()
    first = (await chat(client, f"帮我找5个和{wallets[0]}这个短线高手风格相似的钱包", sid)).json()
    assert first["code"] == "OK"
    source = first["data"]["items"]
    provider = MockDuneProvider()
    for row in provider.rows:
        if row["wallet_address"] == source[0]["wallet_address"]:
            row["realized_pnl_sol"] = "100000"
            row["features"] = {"vector_inputs": None, "missing_reasons": ["TEST_CHANGED_METRICS"]}
    new_batch = await Pipeline(EtlSettings(database_dsn=database["role"]("etl")), provider).run()
    assert new_batch != first["meta"]["batch_id"]
    try:
        second = (
            await chat(client, "在刚才找到的这5个相似钱包里，哪些盈利更多？帮我按盈利金额排一下。", sid)
        ).json()
        assert second["code"] == "OK" and second["meta"]["batch_id"] == first["meta"]["batch_id"]
        assert {x["wallet_address"] for x in second["data"]["items"]} == {x["wallet_address"] for x in source}
        assert {x["evidence_id"] for x in second["data"]["items"]} == {x["evidence_id"] for x in source}
        assert all(x["pnl_sol"] != "100000.000000000000" for x in second["data"]["items"])
    finally:
        async with await psycopg.AsyncConnection.connect(database["admin"], autocommit=True) as conn:
            await conn.execute(
                "UPDATE smart_money.active_snapshot SET batch_id=%s WHERE singleton", (database["batch"],)
            )


async def test_audit_spool_replays_and_deduplicates(client, settings, database):
    audit = Audit(client.app.state.db, settings)
    audit.spool.parent.mkdir(exist_ok=True, parents=True)
    item = {
        "event_id": str(uuid4()),
        "event_name": "replay_test",
        "details": {"code": "SAFE", "password": "secret"},
    }
    audit._spool(item)
    audit._spool(item)
    await audit.start()
    try:
        async with await psycopg.AsyncConnection.connect(database["admin"]) as conn:
            rows = await (
                await conn.execute(
                    "SELECT details FROM smart_money.application_logs WHERE event_id=%s", (item["event_id"],)
                )
            ).fetchall()
        assert len(rows) == 1 and rows[0][0] == {"code": "SAFE"}
        assert not list(audit.spool.parent.glob("audit-*.replay.jsonl"))
    finally:
        await audit.close()


def test_audit_outage_disk_budget_is_bounded(settings):
    audit = Audit(None, settings)
    audit.spool.parent.mkdir(exist_ok=True, parents=True)
    item = {
        "event_id": str(uuid4()),
        "event_name": "disk_budget_test",
        "details": {"code": "x" * 256, "reason": "x" * 256},
    }
    for _ in range(1700):
        audit._spool(item)
    assert sum(p.stat().st_size for p in audit.spool.parent.glob("audit-*.jsonl")) <= MAX_SPOOL_TOTAL


async def test_audit_failure_preserves_business_result_and_can_replay(client, settings, database):
    audit = Audit(client.app.state.db, settings)
    await audit.start()

    async def unavailable(item):
        raise psycopg.OperationalError("secret DB credentials")

    audit._deliver = unavailable
    event_id = str(uuid4())
    audit.queue.put_nowait({"event_id": event_id, "event_name": "failure_test", "details": {"code": "TEST"}})
    await audit.queue.join()
    assert audit.spool.exists() and "secret" not in audit.spool.read_text()
    await audit.close()
    recovered = Audit(client.app.state.db, settings)
    await recovered.start()
    try:
        async with await psycopg.AsyncConnection.connect(database["admin"]) as conn:
            assert (
                await (
                    await conn.execute(
                        "SELECT count(*) FROM smart_money.application_logs WHERE event_id=%s", (event_id,)
                    )
                ).fetchone()
            )[0] == 1
    finally:
        await recovered.close()


async def test_q5_after_similar_source_has_no_vector_is_friendly_no_data(client, chat, wallets):
    session = uuid4()
    first = (await chat(client, f"帮我找5个和{wallets[7]}这个短线高手风格相似的钱包", session)).json()
    assert first["code"] == "VECTOR_NOT_FOUND"
    second = (
        await chat(client, "在刚才找到的这5个相似钱包里，哪些盈利更多？帮我按盈利金额排一下。", session)
    ).json()
    assert second["code"] == "NO_DATA" and second["status"] == "no_data"
