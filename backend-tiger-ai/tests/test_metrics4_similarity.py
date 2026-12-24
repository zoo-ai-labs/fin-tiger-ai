"""Four-metric cosine contract: hand-solvable endpoints and actual SQL/API/evidence."""
# ruff: noqa: F811
from decimal import Decimal
from uuid import uuid4

import httpx
import psycopg
from psycopg.types.json import Jsonb
import pytest
from pydantic import ValidationError

from smart_money_agent.api import create_app
from smart_money_agent.errors import AgentError
from smart_money_agent.responses import SimilarItem
from smart_money_agent.questions import q4
from test_rag import scope_for, active_batch
from test_rag_cases import stage_batch, repository  # noqa: F401


async def prepare(conn, batch, wallets, *, missing=None, same=False, junk=False):
    await conn.execute("UPDATE smart_money.wallet_metrics SET eligible=false WHERE batch_id=%s", (batch,))
    await conn.execute("DELETE FROM smart_money.wallet_vectors WHERE batch_id=%s", (batch,))
    for i, address in enumerate(wallets[:3]):
        pnl = 10 if same or i < 2 else 30
        await conn.execute(
            "UPDATE smart_money.wallet_metrics SET eligible=true,labels='{}',realized_pnl_sol=%s,"
            "invested_capital_sol=%s,winning_closes=1,losing_closes=1,breakeven_closes=0,"
            "trade_count=10,token_count=1,active_days=1,features=%s::jsonb "
            "WHERE batch_id=%s AND wallet_address=%s AND window_days=30",
            (pnl, pnl*10, '{"vector_inputs":[999,0,999,999,0,0,0,0,0,0,0,0,0,0,0,0]}' if junk else '{"vector_inputs":null}', batch, address))
    if missing == 'roi':
        await conn.execute("UPDATE smart_money.wallet_metrics SET invested_capital_sol=0 WHERE batch_id=%s AND wallet_address=%s", (batch,wallets[0]))
    if missing == 'win_rate':
        await conn.execute("UPDATE smart_money.wallet_metrics SET winning_closes=0,losing_closes=0 WHERE batch_id=%s AND wallet_address=%s", (batch,wallets[0]))


@pytest.mark.parametrize('enabled',[False,True])
@pytest.mark.parametrize('junk',[False,True])
async def test_raw_cosine_endpoints_without_any_16d_vectors(settings,wallets,stage_batch,enabled,junk):
    async with stage_batch() as (conn,batch):
        await prepare(conn,batch,wallets,junk=junk)
    async with repository(settings, mode="optimized" if enabled else "baseline") as repo:
        rows=await repo.query('similar_wallets',scope_for(batch,wallets[0]))
        assert [r['wallet_address'] for r in rows]==wallets[1:3]
        assert float(rows[0]['similarity'])==pytest.approx(1,abs=1e-6)
        assert float(rows[0]['cosine_distance'])==pytest.approx(0,abs=1e-6)
        assert float(rows[1]['similarity'])==pytest.approx(-1,abs=1e-6)
        assert float(rows[1]['cosine_distance'])==pytest.approx(2,abs=1e-6)
        for r in rows:
            assert abs(Decimal(r['similarity'])+Decimal(r['cosine_distance'])-1)<Decimal('1e-9')
            assert not {'final_score','common_features','style_similarity','feature_items'} & r.keys()
        dimensions=await repo.select(repo.metrics4_ctes+' SELECT vector_dims(metric_vector) AS dims FROM profiles',
                                     {'batch_id':batch,'window_days':30,'wallet_address':wallets[0]})
        assert dimensions and all(r['dims']==4 for r in dimensions)


@pytest.mark.parametrize('missing',['roi','win_rate'])
async def test_missing_target_metrics_fail_without_zero_imputation(settings,wallets,stage_batch,missing):
    async with stage_batch() as (conn,batch):
        await prepare(conn,batch,wallets,missing=missing)
    async with repository(settings) as repo:
        with pytest.raises(AgentError) as error:
            await repo.query('similar_wallets',scope_for(batch,wallets[0]))
    assert error.value.code=='VECTOR_NOT_FOUND'


async def test_all_constant_population_has_no_defined_cosine(settings,wallets,stage_batch):
    async with stage_batch() as (conn,batch):
        await prepare(conn,batch,wallets,same=True)
    async with repository(settings) as repo:
        with pytest.raises(AgentError) as error:
            await repo.query('similar_wallets',scope_for(batch,wallets[0]))
    assert error.value.code=='VECTOR_NOT_FOUND'


async def test_optimized_filters_raw_cosine_and_never_fills_removed_candidates(settings,wallets,stage_batch):
    async with stage_batch() as (conn,batch):
        await prepare(conn,batch,wallets)
    config=settings.model_copy(update={'rag_min_cosine_similarity':0})
    async with repository(config,mode="optimized",threshold=0) as repo:
        rows=await repo.query('similar_wallets',scope_for(batch,wallets[0]))
    assert [r['wallet_address'] for r in rows]==[wallets[1]]
    assert rows[0]['retrieval_diagnostics']['policy_version']=='metrics4-filter-v1'
    assert rows[0]['retrieval_diagnostics']['filtered_candidates']==1


@pytest.mark.parametrize('enabled',[False,True])
async def test_api_contract_and_four_metric_summary(settings,chat,database,wallets,stage_batch,enabled):
    async with stage_batch() as (conn,batch):
        await prepare(conn,batch,wallets)
    app=create_app(settings.model_copy(update={'rag_optimization_enabled':enabled}))
    async with active_batch(database,batch),app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test',headers={'x-api-key':'test-a'}) as client:
            out=(await chat(client,q4(wallets[0]))).json()
    assert out['code']=='OK',out
    assert out['meta']['similarity_basis']=='pnl_roi_win_rate_trade_count'
    assert out['meta']['similarity_version']=='performance4-log-z-cosine-v1'
    assert len(out['data']['items'])==2 and out['data']['target']['wallet_address']==wallets[0]
    assert float(out['data']['items'][1]['similarity'])<0
    for item in out['data']['items']:
        assert not {'final_score','common_features','features'} & item.keys()
    assert not any(term in out['analysis']['summary'] for term in ['持有时间','回撤','币种','活跃天数'])
    assert set(out['analysis']['evidence_ids'])=={i['evidence_id'] for i in out['data']['items']}|{out['data']['target']['evidence_id']}


@pytest.mark.parametrize('field',['final_score','common_features'])
def test_removed_fields_are_rejected_by_public_schema(field):
    address='11111111111111111111111111111111'
    item={'wallet_address':address,'explorer_url':'https://explorer.solana.com/address/'+address,
          'pnl_sol':'1','roi':'0.1','win_rate':'0.5','trade_count':10,'evidence_id':'test',
          'rank':1,'similarity':'-0.5','cosine_distance':'1.5'}
    item[field]=[] if field=='common_features' else '0.9'
    with pytest.raises(ValidationError):
        SimilarItem.model_validate(item)


@pytest.mark.parametrize('action',['replay','rerank'])
async def test_old_similarity_policy_is_not_replayed_or_used_as_source(client,chat,database,wallets,action):
    sid,rid=uuid4(),uuid4()
    message=q4(wallets[0])
    old=(await chat(client,message,sid,rid)).json()
    assert old['code']=='OK'
    old['meta'].pop('similarity_version')
    for item in old['data']['items']:
        item['final_score']='0.99'
        item['common_features']=[]
    async with await psycopg.AsyncConnection.connect(database['admin'],autocommit=True) as conn:
        await conn.execute('UPDATE smart_money.conversation_logs SET response_payload=%s WHERE request_id=%s',(Jsonb(old),rid))
    response=await chat(client,message,sid,rid) if action=='replay' else await chat(client,'请对前面Q4返回的短线相似钱包按盈利排序',sid)
    body=response.json()
    assert body['code']==('QUERY_VERSION_CHANGED' if action=='replay' else 'NEEDS_CLARIFICATION'),body
    assert body['data'] is None
