"""阶段5（11.5.1）：先验证检索过程，再验证结果交付。
阅读链路：Repository.query("similar_wallets") → similar.sql
→ 权限/窗口/版本过滤 → 单路余弦向量检索 → SQL共同证据 → LLM受约束总结。
Q5：Router.resolve/Sessions.source → rerank.sql，只排序原候选，再依据第一名证据生成点评。
"""

from contextlib import asynccontextmanager
from decimal import Decimal
from uuid import uuid4
import httpx
import psycopg
import pytest
from data_etl.pipeline import Pipeline
from fixture_data import RegressionDuneProvider as MockDuneProvider
from data_etl.settings import EtlSettings
from smart_money_agent.api import create_app
from smart_money_agent.llm.providers import MockModel
from smart_money_agent.security.tool_gate import Scope


def scope_for(batch, target, window=30):
    return Scope(
        "alice",
        str(uuid4()),
        str(uuid4()),
        "similar_wallet",
        "similar_short" if window == 30 else "similar_steady",
        batch,
        window,
        wallet_address=target,
        limit=5,
    )


@pytest.fixture
async def rag_batch(database, wallets):
    """Create unpublished test evidence, inject candidate faults, then freeze it.

    These snapshots intentionally exercise online defenses independently of ETL's
    own validation. They never mutate published baseline rows or the active pointer.
    """

    async def create(mode):
        batch = str(uuid4())
        async with await psycopg.AsyncConnection.connect(database["admin"], autocommit=True) as conn:
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO smart_money.data_batches "
                    "(batch_id,source,chain,as_of,source_watermark,source_executions,metric_version,feature_version,source_hash,status) "
                    "SELECT %s,source,chain,as_of,source_watermark,source_executions,metric_version,feature_version,%s,'loading' "
                    "FROM smart_money.data_batches WHERE batch_id=%s",
                    (batch, "rag-test-" + batch, database["batch"]),
                )
                fields = (
                    "wallet_address,window_days,realized_pnl_sol,invested_capital_sol,winning_closes,losing_closes,"
                    "breakeven_closes,trade_count,token_count,active_days,labels,features,data_coverage,eligible,exclusion_reasons"
                )
                await conn.execute(
                    f"INSERT INTO smart_money.wallet_metrics(batch_id,{fields}) SELECT %s,{fields} FROM smart_money.wallet_metrics WHERE batch_id=%s",
                    (batch, database["batch"]),
                )
                await conn.execute(
                    "INSERT INTO smart_money.wallet_vectors "
                    "(batch_id,wallet_address,window_days,feature_version,behavior_vector,document_terms,document_text,trusted) "
                    "SELECT %s,wallet_address,window_days,feature_version,behavior_vector,document_terms,document_text,trusted "
                    "FROM smart_money.wallet_vectors WHERE batch_id=%s",
                    (batch, database["batch"]),
                )
                if mode == "filters":
                    await conn.execute(
                        "UPDATE smart_money.wallet_vectors SET feature_version='different-scaler' WHERE batch_id=%s AND wallet_address=%s",
                        (batch, wallets[2]),
                    )
                    await conn.execute(
                        "UPDATE smart_money.wallet_metrics SET labels=jsonb_set(labels,'{short_term,confidence}','\"0.79\"') WHERE batch_id=%s AND wallet_address=%s",
                        (batch, wallets[3]),
                    )
                    await conn.execute(
                        "UPDATE smart_money.wallet_metrics SET eligible=false,labels=labels||jsonb_build_object('blocked',labels->'short_term') WHERE batch_id=%s AND wallet_address=%s",
                        (batch, wallets[4]),
                    )
                    await conn.execute(
                        "UPDATE smart_money.wallet_metrics SET eligible=false WHERE batch_id=%s AND wallet_address=%s",
                        (batch, wallets[5]),
                    )
                    await conn.execute(
                        "UPDATE smart_money.wallet_vectors SET trusted=false WHERE batch_id=%s AND wallet_address=%s",
                        (batch, wallets[8]),
                    )
                if mode in {"ties", "bm25", "bounds"}:
                    await conn.execute(
                        "UPDATE smart_money.wallet_vectors v SET behavior_vector=t.behavior_vector FROM smart_money.wallet_vectors t "
                        "WHERE v.batch_id=%s AND t.batch_id=v.batch_id AND t.window_days=v.window_days AND t.wallet_address=%s",
                        (batch, wallets[0]),
                    )
                if mode == "bm25":
                    await conn.execute(
                        "UPDATE smart_money.wallet_vectors SET document_terms=ARRAY['short_term','short_term','active','wallet'] WHERE batch_id=%s AND wallet_address=%s",
                        (batch, wallets[1]),
                    )
                    await conn.execute(
                        "UPDATE smart_money.wallet_vectors SET document_terms=ARRAY['unrelated','wallet'] WHERE batch_id=%s AND wallet_address=%s",
                        (batch, wallets[2]),
                    )
                if mode == "bounds":
                    await conn.execute(
                        "UPDATE smart_money.wallet_metrics SET eligible=false WHERE batch_id=%s AND wallet_address::text<>ALL(%s::text[])",
                        (batch, wallets[:3]),
                    )
                    await conn.execute(
                        "UPDATE smart_money.wallet_vectors v SET behavior_vector=ARRAY(SELECT -x FROM unnest(t.behavior_vector::real[]) x)::vector(16) "
                        "FROM smart_money.wallet_vectors t WHERE v.batch_id=%s AND v.wallet_address=%s AND t.batch_id=v.batch_id "
                        "AND t.window_days=v.window_days AND t.wallet_address=%s",
                        (batch, wallets[2], wallets[0]),
                    )
                await conn.execute(
                    "UPDATE smart_money.data_batches SET status='published',published_at=now() WHERE batch_id=%s",
                    (batch,),
                )
        return batch

    return create


@asynccontextmanager
async def active_batch(database, batch):
    async with await psycopg.AsyncConnection.connect(database["admin"], autocommit=True) as conn:
        previous = (
            await (
                await conn.execute("SELECT batch_id FROM smart_money.active_snapshot WHERE singleton")
            ).fetchone()
        )[0]
        await conn.execute("UPDATE smart_money.active_snapshot SET batch_id=%s WHERE singleton", (batch,))
        try:
            yield
        finally:
            await conn.execute(
                "UPDATE smart_money.active_snapshot SET batch_id=%s WHERE singleton", (previous,)
            )


class TestRagDuringRetrieval:
    async def test_filters_precede_both_retrieval_rankings(self,client,database,wallets,rag_batch):
        batch=await rag_batch('filters')
        for window in [30,180]:
            rows=await client.app.state.service.repository.query('similar_wallets',scope_for(batch,wallets[0],window))
            assert rows and not {r['wallet_address'] for r in rows}&{wallets[0],wallets[4],wallets[5]}
            assert all(str(r['batch_id'])==batch and r['window_days']==window and r['eligible'] and not r['is_blocked'] for r in rows)
            assert all(r['roi'] is not None and r['win_rate'] is not None for r in rows)

    async def test_baseline_ignores_text_terms_and_label_weights_for_ranking(self,client,database,wallets,rag_batch):
        batch=await rag_batch('bm25')
        repo=client.app.state.service.repository
        actual=await repo.query('similar_wallets',scope_for(batch,wallets[0]))
        truth=await repo.select(repo.metrics4_ctes+' SELECT wallet_address FROM candidates ORDER BY distance,wallet_address LIMIT 5',{'batch_id':batch,'window_days':30,'wallet_address':wallets[0]})
        assert [r['wallet_address'] for r in actual]==[r['wallet_address'] for r in truth]
        assert any(float(r['cosine_distance'])>0 for r in actual)  # equal old 16D vectors do not imply equal four-metric vectors

    async def test_repeated_cosine_queries_use_stable_order(self,client,database,wallets,rag_batch):
        batch=await rag_batch('ties')
        query=client.app.state.service.repository.query
        first=await query('similar_wallets',scope_for(batch,wallets[0]))
        second=await query('similar_wallets',scope_for(batch,wallets[0]))
        assert [(r['wallet_address'],r['cosine_distance']) for r in first]==[(r['wallet_address'],r['cosine_distance']) for r in second]
        assert [(Decimal(r['cosine_distance']),r['wallet_address']) for r in first]==sorted((Decimal(r['cosine_distance']),r['wallet_address']) for r in first)


class TestRagPostRetrieval:
    async def test_raw_similarity_and_distance_identity(self,client,wallets,rag_batch):
        batch=await rag_batch('bounds')
        rows=await client.app.state.service.repository.query('similar_wallets',scope_for(batch,wallets[0]))
        assert {r['wallet_address'] for r in rows}==set(wallets[1:3])
        for r in rows:
            assert -1<=Decimal(r['similarity'])<=1 and 0<=Decimal(r['cosine_distance'])<=2
            assert abs(Decimal(r['similarity'])+Decimal(r['cosine_distance'])-1)<Decimal('1e-9')

    async def test_removed_fields_are_not_computed_or_returned(self,client,database,wallets):
        repo=client.app.state.service.repository
        rows=await repo.query('similar_wallets',scope_for(database['batch'],wallets[0]))
        assert rows and all(not {'final_score','common_features','feature_items','style_similarity'}&r.keys() for r in rows)
        assert all('metric_vector' in r for r in rows)

    async def test_q5_cannot_expand_two_original_candidates_or_drop_a_loss(
        self, client, chat, database, wallets
    ):
        provider = MockDuneProvider()
        provider.rows = [
            r for r in provider.rows if r["wallet_address"] in {wallets[0], wallets[1], wallets[8]}
        ]
        # Capture the old pointer BEFORE Pipeline.run atomically publishes its batch.
        async with active_batch(database, database["batch"]):
            batch = await Pipeline(EtlSettings(database_dsn=database["role"]("etl")), provider).run()
            session = uuid4()
            original = (
                await chat(client, f"帮我找5个和{wallets[0]}这个短线高手风格相似的钱包", session)
            ).json()
            assert original["code"] == "OK", original
            source = original["data"]["items"]
            assert {x["wallet_address"] for x in source} == {wallets[1], wallets[8]}
            assert len(source) == 2 and any(Decimal(x["pnl_sol"]) < 0 for x in source)
            result = (
                await chat(
                    client, "在刚才找到的这5个相似钱包里，哪些盈利更多？帮我按盈利金额排一下。", session
                )
            ).json()
            assert result["code"] == "OK" and result["meta"]["returned_count"] == 2
            items = result["data"]["items"]
            assert {x["wallet_address"] for x in items} == {x["wallet_address"] for x in source}
            assert items[-1]["wallet_address"] == wallets[8] and Decimal(items[-1]["pnl_sol"]) < 0
            assert all(x["evidence_id"].startswith(batch) for x in items)

    async def test_retrieval_uses_dedicated_grounded_summary(self, settings, chat, wallets):
        class UntrustedReasoner(MockModel):
            async def json(self, purpose, payload, deadline):
                if purpose == "interpret":
                    raise AssertionError("Q4/Q6 must not invoke the interpretation model")
                return await super().json(purpose, payload, deadline)

        app = create_app(settings, UntrustedReasoner())
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://127.0.0.1",
                headers={"x-api-key": "test-a"},
            ) as client,
        ):
            result = (await chat(client, f"帮我找5个和{wallets[0]}这个短线高手风格相似的钱包")).json()
            assert result["status"] == "ok" and result["code"] == "OK" and result["analysis"]["summary"]
            assert (
                len(result["data"]["items"]) == 5
                and "999999" not in str(result)
                and "attacker" not in str(result)
            )
            assert all(
                Decimal("-1") <= Decimal(x["similarity"]) <= Decimal("1") for x in result["data"]["items"]
            )
