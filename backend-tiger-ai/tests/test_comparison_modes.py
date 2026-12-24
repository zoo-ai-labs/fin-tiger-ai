"""Q8-Q10 boundaries: independent full oracle, SQL modes, scope, replay and cold gold."""
# ruff: noqa: F811
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from smart_money_agent import dataset_cli as ds, experiment_cli as ex, eval_suite_cli as suite, questions
from smart_money_agent.api import create_app
from smart_money_agent.models import ToolProposal
from smart_money_agent.security.tool_gate import Scope, ToolGate
from smart_money_agent.errors import Forbidden
from smart_money_agent.dataset_comparison_reference import reference_comparison
from test_rag import active_batch
from test_rag_cases import stage_batch, repository  # noqa: F401
from test_wallet_dataset import large_snapshot  # noqa: F401
from test_thirteen_questions import config_for


async def cohort(conn, batch, wallets, *, count=6, missing=False, identical=False):
    await conn.execute('UPDATE smart_money.wallet_metrics SET eligible=false WHERE batch_id=%s', (batch,))
    chosen = sorted(wallets)[:count]
    for i, address in enumerate(chosen):
        pnl = 100 if identical else [100, 99, 101, -100, 80, 100][i]
        capital = 1000 if identical else [1000, 990, 1000, 1000, 400, 1000][i]
        wins, losses = (6, 4) if identical else [(6,4),(6,4),(5,5),(9,1),(1,9),(6,4)][i]
        if missing and i in {0, 1}:
            capital, wins, losses = 0, 0, 0
        await conn.execute(
            "UPDATE smart_money.wallet_metrics SET eligible=true,labels='{}',realized_pnl_sol=%s,"
            "invested_capital_sol=%s,winning_closes=%s,losing_closes=%s,breakeven_closes=0,"
            "trade_count=%s,token_count=1,active_days=1 WHERE batch_id=%s AND wallet_address=%s AND window_days=30",
            (pnl, capital, wins, losses, 10 if identical else [70,70,72,100,20,70][i], batch, address))
    return chosen


@pytest.mark.parametrize('missing', [False, True])
@pytest.mark.parametrize('per_metric_limit', [1, 3])
async def test_metric_nearest_modes_equal_full_oracle_and_keep_ties_nulls(settings, database, wallets, stage_batch, missing, per_metric_limit):
    async with stage_batch() as (conn, batch):
        chosen = await cohort(conn, batch, wallets, missing=missing)
    params = {'batch_id':batch, 'window_days':30, 'wallet_address':chosen[0], 'limit':4*per_metric_limit,
              'per_metric_limit':per_metric_limit}
    async with await ds.connect(database['role']('eval')) as conn:
        gold, _ = await reference_comparison(conn, 'similar_per_metric', params)
    outputs = []
    for mode in ['baseline','optimized']:
        scope = Scope('alice',str(uuid4()),str(uuid4()),'similar_wallet','similar_per_metric',batch,30,
                      wallet_address=chosen[0],limit=4*per_metric_limit,per_metric_limit=per_metric_limit)
        async with repository(settings, mode=mode) as repo:
            rows = await repo.query('metric_nearest_wallets', scope)
        from smart_money_agent.responses import render_data
        body = render_data(scope, rows)
        expected = deepcopy(gold)
        expected.pop('target')
        body.pop('target')
        assert not ex.compare(body, expected), ex.compare(body, expected)
        if missing:
            assert all(set(i['matched_metrics']) <= {'pnl_sol','trade_count'} for i in body['items'])
        elif per_metric_limit == 1:
            first = next(i for i in body['items'] if 'roi' in i['matched_metrics'])
            assert first['wallet_address'] == chosen[1]  # ROI tie -> smallest address.
            assert len(first['matched_metrics']) > 1  # One wallet keeps every matching axis.
        outputs.append(body)
    assert outputs[0] == outputs[1]


@pytest.mark.parametrize('count', [1,2,3,4,5,6])
@pytest.mark.parametrize('requested', [3,5])
async def test_max_diversity_pruning_preserves_exact_optimum_with_sparse_pool(settings,database,wallets,stage_batch,count,requested):
    async with stage_batch() as (conn,batch):
        await cohort(conn,batch,wallets,count=count)
    async with await ds.connect(database['admin']) as conn:
        gold, bounds = await reference_comparison(conn,'max_diverse_wallets',
            {'batch_id':batch,'window_days':30,'wallet_address':None,'limit':requested})
    from smart_money_agent.responses import render_data
    for mode in ['baseline','optimized']:
        scope=Scope('alice',str(uuid4()),str(uuid4()),'similar_wallet','max_diverse_wallets',batch,30,limit=requested)
        async with repository(settings,mode=mode) as repo:
            rows=await repo.query('max_diverse_wallets',scope)
        # A singleton normalization population is a zero vector and is excluded.
        assert len(rows) == min(requested, len(bounds['available_wallets']))
        actual=render_data(scope,rows)
        assert not ex.compare(actual,gold), ex.compare(actual,gold)
        if rows:
            diag=rows[0]['comparison_diagnostics']
            for key in ['min_pair_distance','mean_pair_distance']:
                assert ex.numeric_equal(diag[key],bounds[key],Decimal('1e-9'))
            assert diag['evaluated_combinations'] <= diag['total_combinations']


@pytest.mark.parametrize('mode',['baseline','optimized'])
async def test_all_constant_vectors_return_no_data_instead_of_cosine_nan(settings,database,wallets,stage_batch,chat,mode):
    async with stage_batch() as (conn,batch):
        chosen=await cohort(conn,batch,wallets,count=3,identical=True)
    app=create_app(config_for(settings,mode))
    async with active_batch(database,batch),app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test',headers={'x-api-key':'test-a'}) as client:
            for message,code in [(questions.q8(chosen[0]),'VECTOR_NOT_FOUND'),(questions.q10(),'NO_DATA')]:
                out=await chat(client,message)
                assert out.status_code==200 and out.json()['code']==code,out.json()


@pytest.mark.parametrize('mode',['baseline','optimized'])
async def test_single_metric_nearest_replays_but_cannot_inherit_180_days(settings,large_snapshot,chat,mode):
    app=create_app(config_for(settings,mode))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test',headers={'x-api-key':'test-a'}) as client:
            sid,rid=uuid4(),uuid4()
            assert (await chat(client,questions.q5(),sid)).json()['code']=='OK'
            message=f'分别找出与目标钱包{ds.SHORT}的PnL、ROI、胜率、交易次数最接近的1个钱包，合并去重后展示'
            out=await chat(client,message,sid,rid)
            assert out.json()['code']=='OK',out.json()
            assert out.json()['meta']['window_days']==30
            assert (await chat(client,message,sid,rid)).json()==out.json()
            conflicting=await chat(client,message,sid,parameters={'window_days':180})
            assert conflicting.json()['code']=='NEEDS_CLARIFICATION'


@pytest.mark.parametrize('scenario,tool,limit',[('similar_multi_view','multi_view_wallets',3),
                                             ('similar_per_metric','metric_nearest_wallets',4),
                                             ('max_diverse_wallets','max_diverse_wallets',5)])
def test_gate_rejects_scope_expansion_for_new_tools(scenario,tool,limit):
    scope=Scope('alice',str(uuid4()),str(uuid4()),'similar_wallet',scenario,str(uuid4()),30,
                wallet_address=None if scenario=='max_diverse_wallets' else ds.SHORT,limit=limit)
    gate=ToolGate()
    proposal=ToolProposal(action='call',tool_id=tool,args=gate.public_args(scope))
    assert gate.authorize(proposal,scope)==tool
    proposal.args['limit']=100
    with pytest.raises(Forbidden):
        gate.authorize(proposal,scope)


async def test_build_validate_and_two_round_suite_for_current_thirteen(database,settings,large_snapshot,tmp_path):
    dsn=database['role']('eval')
    version='thirteen-test-'+uuid4().hex
    key='thirteen-suite-'+uuid4().hex
    cfg=config_for(settings,'baseline')
    initial=await ds.preview(dsn,version)
    assert initial['case_count']==13
    built=await ds.build(dsn,version,expected_hash=initial['dataset_hash'])
    assert built['operation']=='inserted'
    assert (await ds.build(dsn,version))['operation']=='unchanged'
    validation=await ds.validate(dsn,version,require_fresh=True)
    assert validation['automatic_valid'],[c for c in validation['checks'] if not c['passed']]
    try:
        result=await suite.run_suite(dsn,version,cfg,output_dir=tmp_path,run_key=key)
        assert result['complete'] and result['compatible']
        report=await ex.report(dsn,group_key=key)
        assert len(report['runs'])==2
        assert [r['config_snapshot']['mode'] for r in report['runs']]==['baseline','optimized']
        for run in report['runs']:
            assert [r['case_id'] for r in run['cases']]==[f'Q{i}' for i in range(1,14)]
            counts=next(s['metrics'] for s in run['summaries'] if s['scope_key']=='overall')
            assert counts['total']==counts['executed_count']==13
            assert counts['forced_count']==2 and counts['FN']==1
            assert counts['TP']+counts['FP']==12
            assert next(c for c in run['cases'] if c['case_id']=='Q10')['evaluation']['forced'] is False
            assert next(c for c in run['cases'] if c['case_id']=='Q13')['evaluation']['forced'] is True
        # Save real isolated-suite evidence before the temporary PostgreSQL is destroyed.
        from shutil import copytree
        destination=Path(__file__).parents[1]/'reports/q1-q13-v2-isolated-suite'
        copytree(tmp_path/key,destination,dirs_exist_ok=True)
        (destination/'README.md').write_text('隔离临时PostgreSQL、1000条合成数据、模拟模型的实际13题双模式评测。非真实Jev/GLM质量评测；临时库已销毁，报告中的run_id不属于业务数据库。\n')
    finally:
        await ex.freeze(dsn,False)
