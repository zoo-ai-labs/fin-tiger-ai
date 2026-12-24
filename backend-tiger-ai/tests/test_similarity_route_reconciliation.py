"""Q4/Q5 regressions for real Jev subtype drift; no widening to other tools."""
# ruff: noqa: F811
import json
import logging
import time
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from smart_money_agent import dataset_cli as ds, questions
from smart_money_agent.api import create_app
from smart_money_agent.errors import AgentError
from smart_money_agent.llm.providers import LiveModel
from smart_money_agent.models import BusinessRoute, ChatRequest, SCENARIO_INTENTS
from smart_money_agent.routing import Router, reconcile_similarity_route, scenario_for
from test_jev_integration import JevEndpoint, jev_settings
from test_thirteen_questions import config_for
from test_wallet_dataset import large_snapshot  # noqa: F401


def question(wallet):
    return (f'找最多2个与钱包 {wallet}最近180天交易表现最接近的钱包，'
            '用一句话总结返回钱包体现交易表现的共同特点')


class RouteDouble:
    def __init__(self, scenario, window=180, limit=2):
        intent = SCENARIO_INTENTS[scenario]
        self.route = BusinessRoute(intent=intent, scenario=scenario, window_days=window, limit=limit)
        self.calls = []

    async def json(self, purpose, payload, deadline):
        assert purpose == 'route'
        self.calls.append(payload)
        return self.route.model_dump()


class SnapshotDouble:
    def __init__(self):
        self.calls = []

    async def snapshot(self, batch=None):
        self.calls.append(batch)
        return {'batch_id': str(uuid4())}


@pytest.mark.parametrize('wallet', [ds.SHORT, ds.LONG])
@pytest.mark.parametrize('model_scenario', ['similar_steady', 'similar_short', 'similar_long'])
@pytest.mark.parametrize('model_window', [None, 30, 180])
async def test_literal_q5_window_corrects_only_same_family(wallet, model_scenario, model_window, caplog):
    repo = SnapshotDouble()
    model = RouteDouble(model_scenario, model_window)
    router = Router(SimpleNamespace(json_retries=0), model, repo, None)
    request = ChatRequest(request_id=uuid4(),session_id=uuid4(),message=question(wallet))
    recent = [{'context_summary': {'scenario': 'similar_short','window_days':30}}]
    with caplog.at_level(logging.INFO):
        scope = await router.resolve(request, 'alice', None, recent, time.monotonic()+2)
    assert (scope.intent,scope.scenario,scope.window_days,scope.limit,scope.wallet_address) == (
        'similar_wallet','similar_long',180,2,wallet)
    assert len(model.calls)==1 and len(repo.calls)==1
    assert wallet not in caplog.text and request.message not in caplog.text
    if model_scenario!='similar_long' or model_window!=180:
        assert 'route_similarity_reconciled' in caplog.text


@pytest.mark.parametrize('message,expected', [
    (f'找最多2个与钱包 {ds.SHORT}最近30天表现最接近的钱包','similar_short'),
    (f'找最多2个与钱包 {ds.SHORT}最近180天稳健交易风格最接近的钱包','similar_steady'),
])
async def test_explicit_30_and_explicit_steady_remain_distinct(message, expected):
    model=RouteDouble('similar_long',180)
    router=Router(SimpleNamespace(json_retries=0),model,SnapshotDouble(),None)
    req=ChatRequest(request_id=uuid4(),session_id=uuid4(),message=message)
    scope=await router.resolve(req,'alice',None,[],time.monotonic()+2)
    assert scope.scenario==expected
    assert scope.window_days==(30 if expected=='similar_short' else 180)


@pytest.mark.parametrize('scenario,window,limit', [
    ('wallet_profile',180,2), ('similar_multi_view',30,2), ('similar_per_metric',30,2),
    ('diverse_wallets',30,2), ('max_diverse_wallets',30,2), ('unknown',None,None),
])
async def test_cross_capability_mismatches_still_fail_before_market_read(scenario,window,limit):
    repo=SnapshotDouble()
    router=Router(SimpleNamespace(json_retries=0),RouteDouble(scenario,window,limit),repo,None)
    req=ChatRequest(request_id=uuid4(),session_id=uuid4(),message=question(ds.LONG))
    with pytest.raises(AgentError) as error:
        await router.resolve(req,'alice',None,[],time.monotonic()+2)
    assert error.value.code=='NEEDS_CLARIFICATION'
    assert repo.calls==[]


@pytest.mark.parametrize('parameters,model_limit', [({'window_days':30},2), ({'limit':3},2), ({},3)])
async def test_explicit_parameter_or_result_count_conflicts_still_rejected(parameters, model_limit):
    repo=SnapshotDouble()
    router=Router(SimpleNamespace(json_retries=0),RouteDouble('similar_long',180,model_limit),repo,None)
    req=ChatRequest(request_id=uuid4(),session_id=uuid4(),message=question(ds.LONG),parameters=parameters)
    with pytest.raises(AgentError) as error:
        await router.resolve(req,'alice',None,[],time.monotonic()+2)
    assert error.value.code=='NEEDS_CLARIFICATION' and not repo.calls


def test_ambiguous_windows_and_missing_literal_window_are_not_reconciled():
    route=BusinessRoute(intent='similar_wallet',scenario='similar_short',window_days=30,limit=2)
    for text in [f'找与钱包{ds.LONG}长期表现接近的钱包',
                 f'找与钱包{ds.LONG}最近30天和180天表现接近的钱包']:
        assert reconcile_similarity_route(text,scenario_for(text),route,{})==route


class DriftingEndpoint(JevEndpoint):
    def __init__(self, subtype, window, only_per_metric=False):
        super().__init__()
        self.subtype,self.window=subtype,window
        self.only_per_metric=only_per_metric

    async def __call__(self, request):
        response=await super().__call__(request)
        payload=json.loads(request.content)
        if 'questions' not in payload or 'scenario' not in payload['questions']:
            return response
        if self.only_per_metric and not payload['state']['question'].startswith('分别'):
            return response
        body=response.json()
        for key,value in [('scenario',self.subtype),('window',str(self.window))]:
            answer=body['answers'][key]
            answer.update(choice=value,confidence=1.0,
                          probabilities={k:float(k==value) for k in payload['questions'][key]['criteria']})
        return httpx.Response(200,json=body)


@pytest.mark.parametrize('mode',['baseline','optimized'])
@pytest.mark.parametrize('wallet',[ds.SHORT,ds.LONG])
@pytest.mark.parametrize('subtype,window',[('similar_steady',180),('similar_short',30)])
async def test_full_native_protocol_and_sql_with_misclassified_subtype(settings,large_snapshot,chat,mode,wallet,subtype,window):
    cfg=jev_settings(config_for(settings,mode))
    endpoint=DriftingEndpoint(subtype,window)
    model=LiveModel(cfg,httpx.AsyncClient(transport=httpx.MockTransport(endpoint)))
    app=create_app(cfg,model=model)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test',headers={'x-api-key':'test-a'}) as client:
            sid=uuid4()
            previous=(await chat(client,questions.q4(ds.SHORT),sid)).json()
            assert previous['code']=='OK' and previous['scenario']=='similar_short',previous
            out=(await chat(client,question(wallet),sid)).json()
    assert out['code']=='OK',out
    assert out['scenario']=='similar_long' and out['meta']['window_days']==180
    assert out['meta']['rag_mode']==mode and out['meta']['requested_count']==2
    assert len(out['data']['items'])==2 and out['data']['target']['wallet_address']==wallet
    assert out['analysis']['summary']
    assert len([c for c in endpoint.calls if c[0]=='route'])==2


Q9_TEXT=(f'分别找出与目标钱包{ds.SHORT}的 PnL、ROI、胜率、交易次数最接近的1个钱包，合并去重后展示')


@pytest.mark.parametrize('model_scenario',['similar_short','similar_long','similar_steady','similar_multi_view','similar_per_metric'])
@pytest.mark.parametrize('model_window',[None,30,180])
@pytest.mark.parametrize('model_limit',[1,4])
async def test_explicit_per_metric_task_uses_four_independent_queries_and_fixed_30_days(model_scenario,model_window,model_limit):
    repo=SnapshotDouble()
    router=Router(SimpleNamespace(json_retries=0),RouteDouble(model_scenario,model_window,model_limit),repo,None)
    req=ChatRequest(request_id=uuid4(),session_id=uuid4(),message=Q9_TEXT)
    scope=await router.resolve(req,'alice',None,[{'context_summary':{'scenario':'similar_long','window_days':180}}],time.monotonic()+2)
    assert (scope.scenario,scope.window_days,scope.limit,scope.wallet_address)==('similar_per_metric',30,4,ds.SHORT)
    assert len(repo.calls)==1


@pytest.mark.parametrize('scenario,window,limit',[
    ('metric_definitions',None,None),('wallet_profile',180,2),('unknown',None,None),
    ('top_wallets',30,2),('max_diverse_wallets',30,3),
])
async def test_per_metric_reconciliation_never_promotes_other_intent_families(scenario,window,limit):
    repo=SnapshotDouble()
    router=Router(SimpleNamespace(json_retries=0),RouteDouble(scenario,window,limit),repo,None)
    req=ChatRequest(request_id=uuid4(),session_id=uuid4(),message=Q9_TEXT)
    with pytest.raises(AgentError) as error:
        await router.resolve(req,'alice',None,[],time.monotonic()+2)
    assert error.value.code=='NEEDS_CLARIFICATION' and not repo.calls


@pytest.mark.parametrize('message,parameters,model_limit',[
    (Q9_TEXT,{'window_days':180},4),(Q9_TEXT.replace('的 PnL','最近180天的 PnL'),{},4),
    (Q9_TEXT,{'limit':3},4),(Q9_TEXT,{},2),
])
async def test_per_metric_window_and_count_conflicts_are_not_silently_fixed(message,parameters,model_limit):
    repo=SnapshotDouble()
    router=Router(SimpleNamespace(json_retries=0),RouteDouble('similar_per_metric',180,model_limit),repo,None)
    req=ChatRequest(request_id=uuid4(),session_id=uuid4(),message=message,parameters=parameters)
    with pytest.raises(AgentError) as error:
        await router.resolve(req,'alice',None,[],time.monotonic()+2)
    assert error.value.code=='NEEDS_CLARIFICATION' and not repo.calls


@pytest.mark.parametrize('mode',['baseline','optimized'])
@pytest.mark.parametrize('subtype,window',[('similar_long',180),('similar_multi_view',30),('similar_per_metric',180)])
async def test_original_q9_after_q5_with_drifting_model_and_real_sql(settings,large_snapshot,chat,mode,subtype,window):
    cfg=jev_settings(config_for(settings,mode))
    endpoint=DriftingEndpoint(subtype,window,only_per_metric=True)
    app=create_app(cfg,model=LiveModel(cfg,httpx.AsyncClient(transport=httpx.MockTransport(endpoint))))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test',headers={'x-api-key':'test-a'}) as client:
            sid=uuid4()
            assert (await chat(client,questions.q5(),sid)).json()['code']=='OK'
            out=(await chat(client,Q9_TEXT,sid)).json()
    assert out['code']=='OK',out
    assert out['scenario']=='similar_per_metric' and out['meta']['window_days']==30
    assert out['meta']['requested_count']==4 and 1<=len(out['data']['items'])<=4
    assert out['data']['target']['wallet_address']==ds.SHORT
    assert all(i['matched_metrics'] for i in out['data']['items'])
    assert out['meta']['rag_mode']==mode
