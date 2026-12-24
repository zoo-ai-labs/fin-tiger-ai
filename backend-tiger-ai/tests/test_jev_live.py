"""11.5.5：真实 Jev + 配置中的现有 PostgreSQL，全链路联调。

Q1命令：POST /v1/chat → ChatService → Router/Jev → SingleAgent/Jev
→ ToolGate → Repository.query/rank.sql → smart_money → 持久化响应。
不用 conftest 的临时库、wallets.json、MemoryRepository 或 MemorySessions；
不自动建表/导入数据，连接或快照不可用时明确失败。Q7仅Jev分类，Q8还会调用真实GLM。
"""

import json
import logging
import os
import time
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio

from smart_money_agent.agent import AgentContext, SingleAgent
from smart_money_agent.api import create_app
from smart_money_agent.errors import AgentError
from smart_money_agent.llm.providers import LiveModel
from smart_money_agent.security.tool_gate import Scope
from smart_money_agent.settings import Settings
from smart_money_agent.questions import q3, q4, q7, q9, q8, legacy_steady as q6, LEGACY_RERANK as Q5
from smart_money_agent.storage import Repository, Sessions

pytestmark = pytest.mark.live_jev
logger = logging.getLogger(__name__)


@asynccontextmanager
async def database_app(settings, model):
    """实际API和连接池；只把HTTP服务放在进程内，PostgreSQL和模型仍实际连接。

    model参数用于离线回归复用本入口；真实fixture在下方强制构造LiveModel。
    """
    observations = []

    async def observe(response):
        observations.append(
            {
                "provider": "jev" if response.request.url.path.endswith("/systemone") else "reasoner",
                "host": response.request.url.host,
                "path": response.request.url.path,
                "status": response.status_code,
            }
        )

    for client in {id(c): c for c in (model.router_client, model.client)}.values():
        client.event_hooks["response"].append(observe)
    app = create_app(settings, model)
    async with app.router.lifespan_context(app):
        service = app.state.service
        assert isinstance(service.repository, Repository) and isinstance(service.sessions, Sessions)
        # 先确认实际连接；各业务用例在调用模型前检查快照，unknown不需要市场数据。
        identity = (
            await service.repository.select(
                "SELECT current_database() AS database,current_user AS db_user", {}
            )
        )[0]
        logger.info(
            "live_database_connected database=%s db_user=%s schema=smart_money",
            identity["database"],
            identity["db_user"],
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
            headers={"x-api-key": next(iter(settings.api_keys))},
            timeout=settings.request_timeout + 5,
        ) as client:
            yield SimpleNamespace(
                settings=settings,
                model=model,
                app=app,
                client=client,
                repository=service.repository,
                observed=observations,
            )


@pytest_asyncio.fixture(scope="module")
async def real_jev(tmp_path_factory):
    if os.environ.get("SM_RUN_LIVE_JEV") != "1":
        pytest.skip("Real Jev/database calls require SM_RUN_LIVE_JEV=1")
    env_file = Path(os.environ.get("SM_LIVE_ENV_FILE", Path(__file__).parents[1] / "smart_money_agent/.env"))
    # 保留配置中的reader/session DSN，不使用SM_TEST_ADMIN_DSN或共享临时库fixture。
    settings = Settings(
        _env_file=env_file,
        model_mode="live",
        router_protocol="typesafe",
        network_retries=0,
        log_dir=str(tmp_path_factory.mktemp("jev-live-audit")),
    )
    model = LiveModel(settings)
    try:
        async with database_app(settings, model) as live:
            yield live
    except AgentError as exc:
        pytest.fail(
            f"Real database/model path failed: {exc.code}. Check configured PostgreSQL, "
            "smart_money tables and a fresh published snapshot; no in-memory fallback is used.",
            pytrace=False,
        )
    except Exception as exc:
        # 不打印可能携带DSN、密钥或请求正文的异常详情。
        pytest.fail(
            f"Real database/model path failed: {type(exc).__name__}; no mock database fallback", pytrace=False
        )
    finally:
        await model.close()


async def _post(live, message, session, parameters=None):
    response = await live.client.post(
        "/v1/chat",
        json={
            "request_id": str(uuid4()),
            "session_id": str(session),
            "message": message,
            "parameters": parameters or {},
        },
    )
    out = response.json()
    if response.status_code != 200 or out.get("status") != "ok" or out.get("code") != "OK":
        pytest.fail(
            f"Real API failed: HTTP={response.status_code}, code={out.get('code')}; "
            f"provider observations={live.observed}",
            pytrace=False,
        )
    return out


async def _target(live, snapshot, number):
    """从当前数据库选择具备本题数据的钱包，不能从本地JSON假定它已经入库。"""
    windows = [180] if number == 6 else [30]
    vector_join = (
        "JOIN smart_money.wallet_vectors v ON v.batch_id=m.batch_id "
        "AND v.wallet_address=m.wallet_address AND v.window_days=m.window_days "
        "AND v.trusted AND v.feature_version=%(feature_version)s "
        if number in (4, 5, 6)
        else ""
    )
    rows = await live.repository.select(
        "SELECT m.wallet_address::text AS wallet FROM smart_money.wallet_metrics m "
        + vector_join
        + "WHERE m.batch_id=%(batch_id)s AND m.window_days=ANY(%(windows)s::smallint[]) "
        "AND m.eligible AND NOT m.is_blocked GROUP BY m.wallet_address "
        "HAVING count(DISTINCT m.window_days)=%(window_count)s ORDER BY m.wallet_address LIMIT 1",
        {
            "batch_id": str(snapshot["batch_id"]),
            "windows": windows,
            "window_count": len(windows),
            "feature_version": snapshot["feature_version"],
        },
    )
    if not rows:
        pytest.fail(
            f"Q{number}: configured PostgreSQL has no wallet with required windows/vectors", pytrace=False
        )
    return rows[0]["wallet"]


async def _rank_oracle(repository, batch, window=30, limit=5, watchlist=False, candidates=None, win_rate=False):
    """独立查询指标表验证顺序，不直接复用rank.sql作为预期答案。"""
    filters = " AND realized_pnl_sol>0 AND win_rate>0.70 AND trade_count>=2" if watchlist else ""
    order = "realized_pnl_sol DESC,wallet_address"
    if win_rate:
        filters += " AND win_rate IS NOT NULL AND closed_trades>0"
        order = "win_rate DESC,closed_trades DESC,wallet_address"
    if candidates is not None:
        filters += " AND wallet_address::text=ANY(%(candidates)s::text[])"
    return await repository.select(
        "SELECT wallet_address::text AS wallet_address FROM smart_money.wallet_metrics "
        "WHERE batch_id=%(batch_id)s AND window_days=%(window)s AND eligible AND NOT is_blocked"
        + filters
        + " ORDER BY " + order + " LIMIT %(limit)s",
        {"batch_id": batch, "window": window, "limit": limit, "candidates": candidates},
    )


async def _assert_sql_values(live, out):
    batch = out["meta"]["batch_id"]
    for item in out["data"]["items"]:
        window = item.get("window_days", out["meta"]["window_days"])
        rows = await live.repository.select(
            "SELECT realized_pnl_sol,roi,win_rate,trade_count FROM smart_money.wallet_metrics "
            "WHERE batch_id=%(batch)s AND wallet_address=%(wallet)s AND window_days=%(window)s",
            {"batch": batch, "wallet": item["wallet_address"], "window": window},
        )
        assert len(rows) == 1, "Response has no corresponding database evidence"
        row = rows[0]
        for public, column in [("pnl_sol", "realized_pnl_sol"), ("roi", "roi"), ("win_rate", "win_rate")]:
            assert (None if item[public] is None else Decimal(item[public])) == row[column]
        assert item["trade_count"] == row["trade_count"]
        assert item["evidence_id"] == f"{batch}:{item['wallet_address']}:{window}"


def assert_model_requests(live, observations, number):
    """既验证Jev路由，也要求Q8实际访问配置的GLM解读端点。"""
    jev = [r for r in observations if r["provider"] == "jev"]
    assert jev and all(r["status"] == 200 for r in jev)
    reasoner = [r for r in observations if r["provider"] == "reasoner"]
    if number in (4, 5, 6, 8):
        endpoint = urlsplit(live.settings.reasoner_base_url)
        assert reasoner, f"Q{number}: no GLM interpretation HTTP request was observed"
        assert all(
            r["status"] == 200
            and r["host"] == endpoint.hostname
            and r["path"] == endpoint.path.rstrip("/") + "/chat/completions"
            for r in reasoner
        ), f"Q{number}: GLM interpretation did not succeed at the configured endpoint"
        logger.info(
            "live_reasoner_verified question=Q%s model=%s host=%s request_count=%s",
            number,
            live.settings.reasoner_model_id,
            endpoint.hostname,
            len(reasoner),
        )
    else:
        assert not reasoner, f"Q{number}: pure retrieval must not call the interpretation model"


async def exercise_question(live, number, scenario, intent, window, limit):
    """真实联调和离线HTTP适配回归共用同一套数据库执行/结果断言。"""
    logger.info(
        "live_question question=Q%s database=postgresql model_adapter=%s", number, type(live.model).__name__
    )
    if number == 7:
        before = len(live.observed)
        out = await _post(live, q7(), uuid4())
        assert out["scenario"] == "metric_definitions" and out["intent"] == "metric_explain"
        assert out["meta"]["batch_id"] is None and out["meta"]["window_days"] is None
        assert [r["code"] for r in out["data"]["items"]] == ["pnl", "win_rate", "roi", "trade_count"]
        assert out["analysis"] is None
        assert_model_requests(live, live.observed[before:], number)
        async with live.app.state.db.session.connection() as conn:
            saved = await (await conn.execute("SELECT response_payload FROM smart_money.conversation_logs WHERE request_id=%s", (out["request_id"],))).fetchone()
        assert saved["response_payload"] == out
        return q7(), out
    snapshot = await live.repository.snapshot()
    logger.info("live_snapshot_validated batch_id=%s source=%s", snapshot["batch_id"], snapshot["source"])
    batch = str(snapshot["batch_id"])
    target = await _target(live, snapshot, number) if number in (4, 5, 6, 8) else None
    questions = [
        "最近30天，Solana上收益最好的5个交易高手是谁？",
        "最近180天，Solana上收益最好的5个交易高手是谁？",
        q3(),
        q4(target),
        Q5,
        q6(target),
        q7(),
        q8(target),
        q9(),
    ]
    session = uuid4()
    before = len(live.observed)
    source = None
    if number == 5:
        # Q5独立准备Q4，引用真实持久化的短线候选。
        source = await _post(live, questions[3], session)
        assert source["scenario"] == "similar_short" and source["meta"]["window_days"] == 30
    expected = None
    if number in (1, 2, 3, 9):
        expected = await _rank_oracle(live.repository, batch, window, limit, watchlist=number == 9, win_rate=number == 3)
        if not expected:
            pytest.fail(f"Q{number}: configured PostgreSQL has no eligible matching rows", pytrace=False)
    out = await _post(live, questions[number - 1], session, {"window_days": 180} if number == 8 else None)
    assert (out["scenario"], out["intent"], out["meta"]["window_days"]) == (scenario, intent, window)
    assert out["meta"]["batch_id"] == batch, "Active snapshot changed during this test; pause ETL and retry"
    assert out["meta"]["is_mock"] == (snapshot["source"] == "mock_dune")
    items = out["data"]["items"]
    assert items
    await _assert_sql_values(live, out)
    if expected is not None:
        assert [x["wallet_address"] for x in items] == [r["wallet_address"] for r in expected]
        if number in (1, 2):
            assert len(items) == 5, "Top5 test needs at least five eligible wallets in PostgreSQL"
        elif number == 3:
            assert len(items) == min(5, len(expected)) and out["analysis"] is None
            assert [x["rank"] for x in items] == list(range(1, len(items) + 1))
            for item in items:
                rows = await live.repository.select(
                    "SELECT round(win_rate*100,2)::text AS percent FROM smart_money.wallet_metrics "
                    "WHERE batch_id=%(batch)s AND wallet_address=%(wallet)s AND window_days=30",
                    {"batch": batch, "wallet": item["wallet_address"]},
                )
                assert item["win_rate_percent"] == rows[0]["percent"]
    elif number in (4, 6):
        assert len(items) <= 5 and all(x["wallet_address"] != target for x in items)
        assert all(Decimal(-1) <= Decimal(x["similarity"]) <= Decimal(1) for x in items)
    elif number == 5:
        ids = [x["wallet_address"] for x in source["data"]["items"]]
        expected = await _rank_oracle(live.repository, batch, 30, len(ids), candidates=ids)
        assert [x["wallet_address"] for x in items] == [r["wallet_address"] for r in expected]
        assert {x["wallet_address"] for x in items} == set(ids)
        assert out["meta"]["batch_id"] == source["meta"]["batch_id"]
    elif number == 8:
        assert [p["category"] for p in out["analysis"]["summary_points"]] == [
            "performance",
            "activity",
            "caution",
        ]
    if number in (4, 5, 6, 8):
        assert out["analysis"] is not None
    assert_model_requests(live, live.observed[before:], number)
    # 确认该响应确实已写入当前数据库，而不是只构造了返回对象。
    async with live.app.state.db.session.connection() as conn:
        saved = await (
            await conn.execute(
                "SELECT status,batch_id,response_payload FROM smart_money.conversation_logs WHERE request_id=%s",
                (out["request_id"],),
            )
        ).fetchone()
    assert saved and saved["status"] == "completed" and str(saved["batch_id"]) == batch
    assert saved["response_payload"] == out
    logger.info(
        "live_question_verified question=Q%s request_id=%s batch_id=%s row_count=%s",
        number,
        out["request_id"],
        batch,
        len(items),
    )
    return questions[number - 1], out


def print_question_result(number, question, response):
    """仅展示用户可见的API响应，不输出Settings、DSN、HTTP头或模型原始正文。"""
    label = f"Q{number}" if isinstance(number, int) else number
    print(f"\n=== {label} ===\n问题：{question}\n返回结果：", flush=True)
    # 保留API中的金额字符串，避免格式化时转成float损失精度。
    print(json.dumps(response, ensure_ascii=False, indent=2), flush=True)


LIVE_CASES = [
    (1, "top_wallets", "rank_query", 30, 5),
    (2, "top_wallets", "rank_query", 180, 5),
    (3, "top_win_rate", "rank_query", 30, 5),
    (4, "similar_short", "similar_wallet", 30, 5),
    (5, "similar_rerank", "similar_wallet", 30, 5),
    (6, "similar_steady", "similar_wallet", 180, 5),
    (7, "metric_definitions", "metric_explain", None, 4),
    (8, "wallet_profile", "wallet_evaluate", 180, 1),
    (9, "filtered_watchlist", "rank_query", 30, 10),
]


@pytest.mark.parametrize(
    "number,scenario,intent,window,limit",
    LIVE_CASES,
    ids=[f"Q{i}" for i in range(1, 10)],
)
async def test_real_jev_routes_question(real_jev, number, scenario, intent, window, limit, capsys):
    # 保留节点名称和Q1参数ID，原来的命令现在执行完整API/SQL链路。
    question, response = await exercise_question(real_jev, number, scenario, intent, window, limit)
    # pytest默认会隐藏PASSED用例的print。只为结果展示临时关闭捕获，原命令无需加-s。
    with capsys.disabled():
        print_question_result(number, question, response)


async def exercise_unknown_intent(live):
    """未知问题也走真实API和会话表；不要求发布快照，不调用钱包工具或GLM。"""
    message = "天气怎么样？"
    request_id = str(uuid4())
    before = len(live.observed)
    response = await live.client.post(
        "/v1/chat",
        json={
            "request_id": request_id,
            "session_id": str(uuid4()),
            "message": message,
        },
    )
    out = response.json()
    assert response.status_code == 200 and out["status"] == "unknown" and out["code"] == "UNKNOWN_INTENT"
    assert out["message"] == "你好，我支持查询 Solana 聪明钱收益、找相似钱包、解读交易指标和筛选观察清单，欢迎换个问题试试。" and out["intent"] == "unknown"
    assert out["data"] is None and out["analysis"] is None and out["meta"]["batch_id"] is None
    assert_model_requests(live, live.observed[before:], "UNKNOWN_INTENT")
    async with live.app.state.db.session.connection() as conn:
        saved = await (
            await conn.execute(
                "SELECT status,batch_id,response_payload FROM smart_money.conversation_logs WHERE request_id=%s",
                (request_id,),
            )
        ).fetchone()
    assert saved and saved["status"] == "completed" and saved["batch_id"] is None
    assert saved["response_payload"] == out
    return message, out


async def test_real_jev_unknown_intent_returns_friendly_message(real_jev, capsys, caplog):
    caplog.set_level(logging.INFO)
    message, out = await exercise_unknown_intent(real_jev)
    request_logs = [r.getMessage() for r in caplog.records if out["request_id"] in r.getMessage()]
    assert not any("sql_query_started" in line or "agent_started" in line for line in request_logs)
    with capsys.disabled():
        print_question_result("UNKNOWN_INTENT", message, out)


async def test_real_jev_react_call_then_finish(real_jev):
    live = real_jev
    snapshot = await live.repository.snapshot()
    batch = str(snapshot["batch_id"])
    scope = Scope("live-test", str(uuid4()), str(uuid4()), "rank_query", "top_wallets", batch, 30, limit=5)
    ctx = AgentContext(
        scope,
        live.repository,
        live.model,
        live.settings,
        live.app.state.audit,
        time.monotonic() + live.settings.request_timeout,
    )
    before = len(live.observed)
    result = await SingleAgent().ainvoke(ctx)
    assert result["phase"] == "validated" and result["tool_step_count"] == 1
    assert ctx.fallback_code is None
    expected = await _rank_oracle(live.repository, batch)
    assert expected and [r["wallet_address"] for r in ctx.rows] == [r["wallet_address"] for r in expected]
    calls = live.observed[before:]
    assert len(calls) == 2 and all(r["provider"] == "jev" and r["status"] == 200 for r in calls)
