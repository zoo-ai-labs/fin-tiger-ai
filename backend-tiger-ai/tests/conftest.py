"""11.5.1 各阶段共用的测试入口。

纯单元用例只取 wallets（内存数据）；请求 database/client 才会连接 PostgreSQL。
数据库链路：database → bootstrap → MockDuneProvider/Pipeline.run → settings
→ client/create_app → chat/POST /v1/chat。每次 pytest 进程使用独立临时库。
"""

import logging
import os
from uuid import uuid4
import pytest
import pytest_asyncio
import httpx
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from fixture_data import RegressionDuneProvider as MockDuneProvider
from data_etl.pipeline import Pipeline
from data_etl.settings import EtlSettings
from smart_money_agent.settings import Settings
from smart_money_agent.api import create_app
from scripts.bootstrap import bootstrap

logger = logging.getLogger("smart_money.tests")

# 与设计文档 11.5.1 一致；不记录参数化的攻击文本或连接凭据。
TEST_STAGES = {
    "test_question_routing.py": 1,
    "test_agent_unit.py": 2,
    "test_etl.py": 3,
    "test_database_safety.py": 3,
    "test_shared_schema.py": 3,
    "test_security.py": 4,
    "test_rag.py": 5,
    "test_nine_questions.py": 6,
    "test_smart_money.py": 6,
    "test_jev_integration.py": 6,
    "test_models.py": 7,
    "test_reliability.py": 7,
    "test_evaluation.py": 8,
    "test_multi_round_evaluation.py": 9,
}


def pytest_runtest_logreport(report):
    """setup 的 skipped 也可见，避免把未执行的数据库测试当通过。"""
    module = report.nodeid.split("::", 1)[0].rsplit("/", 1)[-1]
    stage = TEST_STAGES.get(module)
    if stage and (report.when == "call" or report.failed or report.skipped):
        logger.info(
            "test_stage_result stage=%s test=%s phase=%s outcome=%s",
            stage,
            report.nodeid.split("[", 1)[0],
            report.when,
            report.outcome,
        )


@pytest.fixture(scope="session")
def wallets():
    return list(dict.fromkeys(r["wallet_address"] for r in MockDuneProvider().rows))


@pytest_asyncio.fixture(scope="session")
async def database():
    admin = os.environ.get("SM_TEST_ADMIN_DSN")
    if not admin:
        logger.info("test_database_skipped reason=SM_TEST_ADMIN_DSN_missing")
        pytest.skip("Set SM_TEST_ADMIN_DSN to run PostgreSQL/pgvector integration tests")
    name = "sm_test_" + uuid4().hex[:12]
    async with await psycopg.AsyncConnection.connect(admin, autocommit=True) as conn:
        await conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    params = conninfo_to_dict(admin)
    params["dbname"] = name
    dsn = make_conninfo(**params)

    def role(group):
        return make_conninfo(**{**params, "user": "sm_mock_" + group})

    try:
        logger.info("test_database_initialize database=%s", name)
        await bootstrap(dsn, True)
        # mock 的是上游钱包来源；下方 ETL、向量生成、批次发布均实际执行 SQL。
        batch = await Pipeline(EtlSettings(database_dsn=role("etl")), MockDuneProvider()).run()
        logger.info("test_database_ready database=%s batch_id=%s source=mock_dune", name, batch)
        yield {"admin": dsn, "role": role, "batch": batch}
    finally:
        async with await psycopg.AsyncConnection.connect(admin, autocommit=True) as conn:
            await conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
        logger.info("test_database_removed database=%s", name)


@pytest.fixture
def settings(database, tmp_path):
    return Settings(
        reader_dsn=database["role"]("reader"),
        session_dsn=database["role"]("session"),
        api_keys={"test-a": "alice", "test-b": "bob"},
        principal_rate_per_minute=10000,
        ip_rate_per_minute=10000,
        log_dir=str(tmp_path),
    )


@pytest_asyncio.fixture
async def client(settings):
    # ASGITransport 省去监听端口，但仍运行真实 API、连接池、会话和 SQL 查询。
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
            headers={"x-api-key": "test-a"},
        ) as c:
            c.app = app
            yield c


@pytest.fixture
def chat():
    async def post(client, message, session=None, request_id=None, parameters=None, key=None):
        body = {
            "message": message,
            "session_id": str(session or uuid4()),
            "request_id": str(request_id or uuid4()),
        }
        if parameters is not None:
            body["parameters"] = parameters
        return await client.post("/v1/chat", json=body, headers={"x-api-key": key} if key else None)

    return post
