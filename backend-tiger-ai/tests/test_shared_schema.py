"""阶段3：共享数据库内的 smart_money 初始化、账号权限与产品边界。

仅使用 SM_TEST_ADMIN_DSN 创建的临时库，不连接真实 contract_audit。
模拟另一个产品已占用 public/business 的情况，以无 CREATEROLE 的产品账号
执行默认 bootstrap、ETL 和 API，确认不依赖旧schema或修改共享对象。
"""

import os
from uuid import uuid4

import httpx
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import pytest
import pytest_asyncio

from data_etl.pipeline import Pipeline
from fixture_data import RegressionDuneProvider as MockDuneProvider
from data_etl.settings import EtlSettings
from scripts.bootstrap import bootstrap
from smart_money_agent.api import create_app
from smart_money_agent.settings import Settings


@pytest_asyncio.fixture
async def shared_owner_database():
    admin = os.environ.get("SM_TEST_ADMIN_DSN")
    if not admin:
        pytest.skip("Set SM_TEST_ADMIN_DSN for shared-schema integration tests")
    suffix = uuid4().hex[:12]
    name, owner = "sm_shared_" + suffix, "sm_owner_" + suffix
    params = conninfo_to_dict(admin)
    params["dbname"] = name
    dsn = make_conninfo(**params)
    created_db = created_role = False
    try:
        async with await psycopg.AsyncConnection.connect(admin, autocommit=True) as conn:
            await conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
            created_db = True
            await conn.execute(
                sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE").format(
                    sql.Identifier(owner)
                )
            )
            created_role = True
        async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
            await conn.execute("CREATE EXTENSION vector")
            await conn.execute(
                sql.SQL("CREATE SCHEMA smart_money AUTHORIZATION {}").format(sql.Identifier(owner))
            )
            # 模拟已有其他产品及旧版本标记。默认初始化不得触碰这些对象或ACL。
            await conn.execute("CREATE SCHEMA business; CREATE TABLE business.wallets(id integer)")
            await conn.execute("INSERT INTO business.wallets VALUES(42)")
            await conn.execute("CREATE TABLE public.smart_money_schema_version(version integer)")
            await conn.execute("INSERT INTO public.smart_money_schema_version VALUES(999)")
            await conn.execute("CREATE TABLE public.audit_vectors(embedding vector(1536))")
            public_acl = (
                await (
                    await conn.execute("SELECT nspacl FROM pg_namespace WHERE nspname='public'")
                ).fetchone()
            )[0]
            extension_oid = (
                await (await conn.execute("SELECT oid FROM pg_extension WHERE extname='vector'")).fetchone()
            )[0]
        yield {
            "admin": dsn,
            "owner": make_conninfo(**{**params, "user": owner}),
            "public_acl": public_acl,
            "extension_oid": extension_oid,
        }
    finally:
        async with await psycopg.AsyncConnection.connect(admin, autocommit=True) as conn:
            if created_db:
                await conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
            if created_role:
                await conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(owner)))


async def test_owner_initializes_only_product_schema_and_runs_q1(shared_owner_database, tmp_path):
    db = shared_owner_database
    # 不传 --mock-logins：产品账号没有 CREATEROLE，扩展也已经由管理员安装。
    await bootstrap(db["owner"])
    await bootstrap(db["owner"])
    batch = await Pipeline(EtlSettings(_env_file=None, database_dsn=db["owner"]), MockDuneProvider()).run()
    settings = Settings(
        _env_file=None,
        reader_dsn=db["owner"],
        session_dsn=db["owner"],
        model_mode="mock",
        api_keys={"test-owner-key": "owner"},
        log_dir=str(tmp_path),
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
            headers={"x-api-key": "test-owner-key"},
        ) as client:
            response = await client.post(
                "/v1/chat",
                json={
                    "request_id": str(uuid4()),
                    "session_id": str(uuid4()),
                    "message": "最近30天收益最好的5个交易高手是谁？",
                },
            )
            result = response.json()
            assert response.status_code == 200 and result["code"] == "OK", result
            assert result["meta"]["batch_id"] == batch and len(result["data"]["items"]) == 5
        # 同产品账号下，reader池仍执行只读事务设置。
        async with app.state.db.reader.connection() as conn:
            with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
                await conn.execute("UPDATE smart_money.wallet_metrics SET trade_count=trade_count")
    async with await psycopg.AsyncConnection.connect(db["admin"], autocommit=True) as conn:
        assert (
            await (
                await conn.execute("SELECT version FROM smart_money.smart_money_schema_version")
            ).fetchone()
        )[0] == 1
        assert (
            await (
                await conn.execute("SELECT count(*) FROM pg_tables WHERE schemaname='smart_money'")
            ).fetchone()
        )[0] == 14
        assert (await (await conn.execute("SELECT id FROM business.wallets")).fetchone())[0] == 42
        assert (
            await (await conn.execute("SELECT version FROM public.smart_money_schema_version")).fetchone()
        )[0] == 999
        assert (
            await (await conn.execute("SELECT nspacl FROM pg_namespace WHERE nspname='public'")).fetchone()
        )[0] == db["public_acl"]
        assert (await (await conn.execute("SELECT oid FROM pg_extension WHERE extname='vector'")).fetchone())[
            0
        ] == db["extension_oid"]
        assert (await (await conn.execute("SELECT to_regclass('public.audit_vectors')")).fetchone())[0]
    async with await psycopg.AsyncConnection.connect(db["owner"], autocommit=True) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await conn.execute("SELECT * FROM public.audit_vectors")
