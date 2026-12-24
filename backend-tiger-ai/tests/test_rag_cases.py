"""Named stage cases for design section 8: actual SQL, controlled unpublished fixtures.

Stage probes reuse the production CTEs, but expectations are hand-specified.
The isolated fixtures pin vectors to ties so feature/keyword inputs can be varied
independently; these are not ETL output and never modify the 1000-row corpus.
"""

from contextlib import asynccontextmanager
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
import time
from unittest.mock import AsyncMock
from uuid import uuid4

import psycopg
import pytest

from smart_money_agent.errors import AgentError
from smart_money_agent.llm.providers import MockModel
from smart_money_agent.rag import catalog_for, validate_summary
from smart_money_agent.storage import Database, Repository
from smart_money_agent.routing import Router
from smart_money_agent.models import ChatRequest
from smart_money_agent.questions import q4, legacy_steady as q6
from test_rag import scope_for


@pytest.fixture
async def stage_batch(database, wallets):
    @asynccontextmanager
    async def create():
        batch = str(uuid4())
        async with await psycopg.AsyncConnection.connect(
            database["admin"], options="-c search_path=pg_catalog,smart_money,public"
        ) as conn:
            await conn.execute(
                "INSERT INTO smart_money.data_batches "
                "(batch_id,source,chain,as_of,source_watermark,source_executions,metric_version,feature_version,source_hash,status) "
                "SELECT %s,source,chain,as_of,source_watermark,source_executions,metric_version,feature_version,%s,'loading' "
                "FROM smart_money.data_batches WHERE batch_id=%s",
                (batch, "rag-stage-" + batch, database["batch"]),
            )
            fields = (
                "wallet_address,window_days,realized_pnl_sol,invested_capital_sol,winning_closes,losing_closes,"
                "breakeven_closes,trade_count,token_count,active_days,labels,features,data_coverage,eligible,exclusion_reasons"
            )
            await conn.execute(
                f"INSERT INTO smart_money.wallet_metrics(batch_id,{fields}) "
                f"SELECT %s,{fields} FROM smart_money.wallet_metrics WHERE batch_id=%s",
                (batch, database["batch"]),
            )
            await conn.execute(
                "INSERT INTO smart_money.wallet_vectors "
                "(batch_id,wallet_address,window_days,feature_version,behavior_vector,document_terms,document_text,trusted) "
                "SELECT %s,wallet_address,window_days,feature_version,behavior_vector,document_terms,document_text,trusted "
                "FROM smart_money.wallet_vectors WHERE batch_id=%s",
                (batch, database["batch"]),
            )
            await conn.execute(
                "UPDATE smart_money.wallet_vectors v SET behavior_vector=t.behavior_vector "
                "FROM smart_money.wallet_vectors t WHERE v.batch_id=%s AND t.batch_id=v.batch_id "
                "AND t.window_days=v.window_days AND t.wallet_address=%s",
                (batch, wallets[0]),
            )
            yield conn, batch
            await conn.execute(
                "UPDATE smart_money.data_batches SET status='published',published_at=now() WHERE batch_id=%s",
                (batch,),
            )

    return create


async def profile(
    conn,
    batch,
    wallet,
    window,
    *,
    frequency="1",
    active="0.5",
    holding="3600",
    drawdown="0.1",
    volatility="0.01",
):
    # Keep count-derived axes coherent; update before publishing the isolated batch.
    await conn.execute(
        "WITH p AS (SELECT %(frequency)s::numeric frequency,%(active)s::numeric active,"
        "%(holding)s::numeric holding,%(drawdown)s::numeric drawdown,%(volatility)s::numeric volatility) "
        "UPDATE smart_money.wallet_metrics m SET trade_count=(p.frequency*m.window_days)::integer,"
        "active_days=(p.active*m.window_days)::integer,winning_closes=6,losing_closes=4,breakeven_closes=0,token_count=10,"
        "features=jsonb_build_object('missing_reasons','[]'::jsonb,'vector_inputs', "
        "(SELECT jsonb_agg(to_jsonb(CASE x.i WHEN 1 THEN p.frequency::text WHEN 2 THEN p.active::text "
        "WHEN 3 THEN p.holding::text WHEN 4 THEN (p.holding*3)::text WHEN 7 THEN '10' WHEN 9 THEN '0.6' "
        "WHEN 10 THEN (m.realized_pnl_sol/NULLIF(m.invested_capital_sol,0))::text "
        "WHEN 11 THEN (p.volatility*m.invested_capital_sol)::text WHEN 12 THEN p.drawdown::text ELSE x.value END) ORDER BY x.i) "
        "FROM jsonb_array_elements_text(m.features->'vector_inputs') WITH ORDINALITY x(value,i))) "
        "FROM p WHERE m.batch_id=%(batch)s AND m.wallet_address=%(wallet)s AND m.window_days=%(window)s",
        {
            "batch": batch,
            "wallet": wallet,
            "window": window,
            "frequency": frequency,
            "active": active,
            "holding": holding,
            "drawdown": drawdown,
            "volatility": volatility,
        },
    )


async def restrict(conn, batch, allowed):
    await conn.execute(
        "UPDATE smart_money.wallet_metrics SET eligible=false WHERE batch_id=%s "
        "AND wallet_address::text<>ALL(%s::text[])",
        (batch, allowed),
    )


@asynccontextmanager
async def repository(settings, threshold=-1, mode="optimized"):
    config = settings.model_copy(
        update={"rag_optimization_enabled": mode == "optimized", "rag_min_cosine_similarity": threshold}
    )
    config.validate_deployment()
    db = Database(config)
    await db.open()
    try:
        yield Repository(db)
    finally:
        await db.close()


async def probe(repo, scope, select):
    # A read-only stage inspection, not a production capability or user SQL API.
    sql = repo.templates["similar_wallets"]
    prefix, sep, _ = sql.rpartition("\nSELECT f.*,jsonb_build_object(")
    assert sep, "optimized stage probe must track the production terminal SELECT"
    snapshot = await repo.snapshot(scope.batch_id)
    return await repo.select(
        prefix + "\n" + select,
        {
            "batch_id": scope.batch_id,
            "window_days": scope.window_days,
            "wallet_address": scope.wallet_address,
            "feature_version": snapshot["feature_version"],
            "style": "short_term" if scope.window_days == 30 else "steady",
            "candidate_limit": repo.db.settings.rag_candidate_limit,
            "min_cosine_similarity": repo.db.settings.rag_min_cosine_similarity,
            "minimum_closes": repo.db.settings.minimum_closes,
            "limit": 5,
        },
    )



@pytest.mark.parametrize("window", [30,180])
@pytest.mark.parametrize("pnl,wins,losses,trades,expected", [
    ("100",6,4,30,[["pnl_positive","roi_high"],["win_high","trades_many"]]),
    ("-100",4,6,29,[["pnl_negative","roi_negative"],["win_middle","trades_few"]]),
    ("0",0,10,30,[["pnl_flat","roi_nonnegative"],["win_low","trades_many"]]),
    ("1",10,0,29,[["pnl_positive","roi_nonnegative"],["win_high","trades_few"]]),
])
async def test_query_variants_follow_four_metrics(settings,wallets,stage_batch,window,pnl,wins,losses,trades,expected):
    async with stage_batch() as (conn,batch):
        await conn.execute("UPDATE smart_money.wallet_metrics SET realized_pnl_sol=%s,invested_capital_sol=500,winning_closes=%s,losing_closes=%s,trade_count=%s,token_count=1,active_days=1 WHERE batch_id=%s AND wallet_address=%s AND window_days=%s",(pnl,wins,losses,trades,batch,wallets[0],window))
    async with repository(settings) as repo:
        rows=await probe(repo,scope_for(batch,wallets[0],window),"SELECT query_id,terms FROM query_variants ORDER BY query_id")
    assert [r['terms'] for r in rows]==expected


@pytest.mark.parametrize("window",[30,180])
async def test_missing_behavior_features_do_not_block_four_metrics(settings,wallets,stage_batch,window):
    async with stage_batch() as (conn,batch):
        await conn.execute("UPDATE smart_money.wallet_metrics SET features='{\"vector_inputs\":null}'::jsonb WHERE batch_id=%s",(batch,))
        await conn.execute("DELETE FROM smart_money.wallet_vectors WHERE batch_id=%s",(batch,))
    async with repository(settings) as repo:
        rows=await repo.query('similar_wallets',scope_for(batch,wallets[0],window))
    assert rows and all('feature_items' not in r and 'common_features' not in r for r in rows)


@pytest.mark.parametrize("window",[30,180])
async def test_stored_behavior_terms_do_not_enter_four_metric_queries(settings,wallets,stage_batch,window):
    async with stage_batch() as (conn,batch):
        await conn.execute("UPDATE smart_money.wallet_vectors SET document_terms=ARRAY['invented_holding_term'] WHERE batch_id=%s",(batch,))
    async with repository(settings) as repo:
        rows=await probe(repo,scope_for(batch,wallets[0],window),"SELECT query_id,terms FROM query_variants")
    assert len(rows)==2 and all('invented_holding_term' not in r['terms'] for r in rows)


@pytest.mark.parametrize("window",[30,180])
@pytest.mark.parametrize("threshold",[-1,0,1])
async def test_raw_cosine_filter_does_not_use_a_composite_score(settings,wallets,stage_batch,window,threshold):
    async with stage_batch() as (_,batch):
        pass
    async with repository(settings,threshold=threshold) as repo:
        rows=await repo.query('similar_wallets',scope_for(batch,wallets[0],window))
    assert all(Decimal(r['similarity'])>=Decimal(threshold) for r in rows)
    assert all('final_score' not in r and 'style_similarity' not in r for r in rows)


@pytest.mark.parametrize("window",[30,180])
async def test_group_claims_use_only_current_four_metrics(settings,wallets,stage_batch,window):
    async with stage_batch() as (_,batch):
        pass
    async with repository(settings) as repo:
        scope=scope_for(batch,wallets[0],window)
        rows=await repo.query('similar_wallets',scope)
        claims=await repo.rag_claims(scope,rows)
    assert claims and {c['claim_code'] for c in claims}<={'PNL_CLOSE','ROI_CLOSE','WIN_RATE_CLOSE','TRADE_COUNT_CLOSE','GROUP_INSUFFICIENT'}


@pytest.mark.parametrize("mode", ["baseline", "optimized"])
@pytest.mark.parametrize(
    "pnls,code",
    [
        pytest.param(["100", "50", "-10"], "WINNER_PROFIT", id="Q5_POST_01"),
        pytest.param(["-1", "-2", "-10"], "WINNER_LOSS", id="Q5_POST_02"),
        pytest.param(["0", "-1", "-2"], "WINNER_BREAKEVEN", id="Q5_POST_03"),
        pytest.param(["50", "50", "-10"], "WINNER_PROFIT", id="Q5_MID_01"),
    ],
)
async def test_q5_pnl_order_and_winner_evidence(settings, wallets, stage_batch, mode, pnls, code):
    async with stage_batch() as (conn, batch):
        for wallet, pnl in zip(wallets[1:4], pnls):
            await conn.execute(
                "UPDATE smart_money.wallet_metrics SET realized_pnl_sol=%s WHERE batch_id=%s AND wallet_address=%s AND window_days=30",
                (pnl, batch, wallet),
            )
            await profile(conn, batch, wallet, 30)
    scope = replace(
        scope_for(batch, wallets[0]),
        scenario="similar_rerank",
        wallet_address=None,
        target_wallet=wallets[0],
        candidate_ids=tuple(wallets[1:4]),
        candidate_set_ref=str(uuid4()),
    )
    async with repository(settings, mode=mode) as repo:
        rows = await repo.query("rerank_existing", scope)
        claims = await repo.rag_claims(scope, rows)
    assert {r["wallet_address"] for r in rows} == set(wallets[1:4])
    expected = sorted(zip(wallets[1:4], map(Decimal, pnls)), key=lambda p: (-p[1], p[0]))
    assert [r["wallet_address"] for r in rows] == [p[0] for p in expected]
    codes = {c["claim_code"] for c in claims}
    assert code in codes and ("WINNER_WIN_RATE" in codes) == (mode == "optimized")
    assert all(c["evidence_ids"] == [rows[0]["evidence_id"]] for c in claims)
    catalog = catalog_for(scope, rows, claims)
    result = await MockModel().json("rag_summary", {"claims": list(catalog.values())}, 0)
    analysis = validate_summary(result, catalog, scope)
    assert analysis["evidence_ids"] == [rows[0]["evidence_id"]]
    assert ("仍然亏损" in analysis["summary"]) == (code == "WINNER_LOSS")


@pytest.mark.parametrize(
    "mode", ["baseline", "optimized"], ids=["COMMON_PRE_01_baseline", "COMMON_PRE_01_optimized"]
)
async def test_missing_target_vector_stops_before_retrieval(mode):
    repo = Repository(
        SimpleNamespace(
            settings=SimpleNamespace(
                rag_mode=mode, minimum_closes=20, rag_candidate_limit=20, rag_min_cosine_similarity=-1
            )
        )
    )
    repo.snapshot = AsyncMock(return_value={"feature_version": "v1"})
    repo.select = AsyncMock(return_value=[])
    with pytest.raises(AgentError) as error:
        await repo.query("similar_wallets", scope_for(str(uuid4()), "target"))
    assert error.value.code == "VECTOR_NOT_FOUND"
    assert repo.select.await_count == 1


@pytest.mark.parametrize(
    "question,wrong_window",
    [
        pytest.param(q4(), 180, id="Q4_PRE_05"),
        pytest.param(q6(), 30, id="Q6_PRE_04"),
    ],
)
async def test_question_and_explicit_window_conflict_before_snapshot(question, wrong_window):
    repo = SimpleNamespace(snapshot=AsyncMock())
    router = Router(SimpleNamespace(json_retries=1), MockModel(), repo, SimpleNamespace())
    request = ChatRequest(
        request_id=uuid4(), session_id=uuid4(), message=question, parameters={"window_days": wrong_window}
    )
    with pytest.raises(AgentError) as error:
        await router.resolve(request, "alice", None, [], time.monotonic() + 10)
    assert error.value.code == "NEEDS_CLARIFICATION"
    repo.snapshot.assert_not_awaited()


@pytest.mark.parametrize("window", [30,180])
async def test_tied_stages_use_stable_address_order(settings,wallets,stage_batch,window):
    async with stage_batch() as (conn,batch):
        for wallet in wallets[:3]:
            await conn.execute("UPDATE smart_money.wallet_metrics SET realized_pnl_sol=100,invested_capital_sol=500,winning_closes=6,losing_closes=4,trade_count=100 WHERE batch_id=%s AND wallet_address=%s AND window_days=%s",(batch,wallet,window))
    async with repository(settings) as repo:
        first=await repo.query('similar_wallets',scope_for(batch,wallets[0],window))
        second=await repo.query('similar_wallets',scope_for(batch,wallets[0],window))
    assert [(r['wallet_address'],r['cosine_distance']) for r in first]==[(r['wallet_address'],r['cosine_distance']) for r in second]
    assert [r['wallet_address'] for r in first[:2]]==sorted(wallets[1:3])
