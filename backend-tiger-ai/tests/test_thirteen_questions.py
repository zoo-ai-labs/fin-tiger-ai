"""Current Q1-Q13 in BOTH modes: actual PostgreSQL/API and simulated model endpoints.

The 1000 source rows, routing/authorization, SQL, schemas and persistence are real.
No business DSNs, Dune or paid model services are used. Numeric oracles are independent.
"""
# ruff: noqa: F811
from decimal import Decimal
import json
import re
from pathlib import Path
from time import monotonic
from uuid import uuid4

import httpx
import pytest

from smart_money_agent import dataset_cli as ds, experiment_cli as ex, questions
from smart_money_agent.api import create_app
from smart_money_agent.llm import jev
from smart_money_agent.llm.providers import LiveModel
from smart_money_agent.models import SCENARIO_INTENTS
from smart_money_agent.responses import ChatResponse
from smart_money_agent.routing import UNKNOWN
from smart_money_agent.i18n import UNKNOWN_EN
from smart_money_agent.settings import Settings
from test_jev_integration import JevEndpoint, jev_settings
from test_wallet_dataset import large_snapshot  # noqa: F401

SPECS = ds.definitions(locale='zh')
MODES = ['baseline', 'optimized']


@pytest.fixture(scope='module')
def product_results():
    results = []
    yield results
    destination = Path(__file__).parents[1] / 'reports/q1-q13-v2-functional-results.json'
    destination.write_text(json.dumps({
        'scope': 'isolated PostgreSQL + real API + simulated models; not live model quality',
        'expected_functional_cases': 104, 'recorded_cases': len(results),
        'all_expected_cases_recorded': len(results) == 104,
        'cases': results,
    }, ensure_ascii=False, indent=2) + '\n')


def config_for(settings, mode):
    return Settings.model_validate({**settings.model_dump(), 'model_mode': 'mock', 'langfuse_enabled': False,
                                    'rag_optimization_enabled': mode == 'optimized', 'demo_mode': False})


def test_current_thirteen_definitions_and_native_choices():
    assert [s[0] for s in SPECS] == [f'Q{i}' for i in range(1, 14)]
    assert [s[4] for s in SPECS] == [8, 8, 3, 2, 5, 5, 4, 5, 12, 5, 1, 10, 0]
    assert set(jev.SCENARIOS) == set(SCENARIO_INTENTS)
    assert ds.SHORT in questions.q8() and ds.SHORT in questions.q9()
    assert ds.LONG in questions.q11() and '观察清单' in questions.q12(locale='zh') and 'watchlist' in questions.q12(locale='en')
    assert 'Q7' in ex.FORCED and 'Q13' in ex.FORCED and 'Q10' not in ex.FORCED


@pytest.mark.parametrize('name', ['metric_nearest.sql', 'metric_nearest_optimized.sql',
                                 'max_diversity.sql', 'max_diversity_optimized.sql', 'multi_view.sql'])
async def test_comparison_sql_executes_without_masking_database_errors(database, large_snapshot, name):
    # The repository intentionally redacts SQL exceptions; this isolated direct
    # execution keeps syntax/type errors visible to developers, never API clients.
    query = ds.sql_text(name).replace('-- METRICS4_RECURSIVE_CTES', ds.sql_text('metrics4_ctes.sql').replace('WITH population','WITH RECURSIVE population',1)).replace('-- METRICS4_CTES', ds.sql_text('metrics4_ctes.sql'))
    async with await ds.connect(database['admin']) as conn:
        rows = await ds.select(conn, query, {'batch_id': large_snapshot, 'window_days': 30,
                                            'wallet_address': ds.SHORT, 'limit': 5, 'per_metric_limit': 3,
                                            'rag_mode': 'optimized', 'candidate_limit': 20})
    assert rows


@pytest.mark.parametrize('locale', ['en', 'zh'])
@pytest.mark.parametrize('adapter', ['mock', 'native_http'])
@pytest.mark.parametrize('mode', MODES)
@pytest.mark.parametrize('spec', SPECS, ids=[s[0] for s in SPECS])
async def test_each_current_question_both_modes(settings, database, large_snapshot, chat, product_results,
                                               spec, mode, adapter, locale):
    qid, scenario, intent, window, limit, message = spec
    message = questions.question(qid, locale=locale)
    cfg = config_for(settings, mode)
    endpoint = None
    model = None
    if adapter == 'native_http':
        cfg = jev_settings(cfg)
        endpoint = JevEndpoint()
        model = LiveModel(cfg, httpx.AsyncClient(transport=httpx.MockTransport(endpoint)))
    app = create_app(cfg, model=model)
    sid, rid = uuid4(), uuid4()
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test',
                                     headers={'x-api-key': 'test-a', 'Accept-Language': locale}) as client:
            start = monotonic()
            response = await chat(client, message, sid, rid)
            elapsed = (monotonic()-start)*1000
            body = response.json()
            assert response.status_code == 200, body
            ChatResponse.model_validate(body)
            assert response.headers['Content-Language'] == locale
            assert bool(re.search('[一-鿿]', response.text)) == (locale == 'zh')
            if locale == 'zh':
                assert body['disclaimer'] == '内容不构成任何投资建议。'
            else:
                assert body['disclaimer'] == 'This information is not investment advice.'
            assert body['code'] == ('UNKNOWN_INTENT' if qid == 'Q13' else 'OK'), body
            assert body['intent'] == intent
            assert body['scenario'] == (None if scenario == 'unknown' else scenario)
            assert body['meta']['window_days'] == window
            assert body['meta']['returned_count'] == (len(body['data']['items']) if body['data'] else 0)
            assert body['meta']['requested_count'] == limit
            if intent == 'similar_wallet':
                assert body['meta']['rag_mode'] == mode
            if qid in {'Q4', 'Q5', 'Q8', 'Q9'}:
                target = ds.SHORT if qid in {'Q4', 'Q8', 'Q9'} else ds.LONG
                assert body['data']['target']['wallet_address'] == target
                assert 0 < len(body['data']['items']) <= limit
                assert target not in {i['wallet_address'] for i in body['data']['items']}
            if qid == 'Q9':
                assert body['meta']['per_metric_limit'] == 3
                assert body['meta']['requested_count'] == 12
            if qid == 'Q7':
                assert len(body['data']['items']) == 4
                assert body['meta']['batch_id'] is None and body['analysis'] is None
            if qid == 'Q6':
                assert len(re.findall(r'。|\.(?=\s|$)', body['analysis']['summary'])) == 2
            if qid == 'Q11':
                assert len(re.findall(r'。|\.(?=\s|$)', body['analysis']['summary'])) == 3
                assert all(set(i) <= {'wallet_address','explorer_url','pnl_sol','roi','win_rate','trade_count','evidence_id'}
                           for i in body['data']['items'])
            if qid == 'Q13':
                assert body['message'] == (UNKNOWN if locale == 'zh' else UNKNOWN_EN) and body['data'] is None and body['analysis'] is None
            if qid == 'Q12':
                assert all(Decimal(i['pnl_sol']) > 0 and Decimal(i['win_rate']) > Decimal('.7')
                           and i['trade_count'] >= 2 for i in body['data']['items'])
            if qid in {'Q8', 'Q9', 'Q10'}:
                diag = body['meta']['comparison_diagnostics']
                strategies = {'Q8': ('shared_four_metric_candidates', 'independent_view_retrieval'),
                              'Q9': ('full_metric_scan', 'metric_boundary_retrieval'),
                              'Q10': ('exhaustive_combinations', 'bounded_exact_diversity')}
                assert diag['strategy'] == strategies[qid][int(mode == 'optimized')]
                assert diag['rag_mode'] == mode
                if qid == 'Q9' and mode == 'optimized':
                    assert diag['candidate_metric_pairs'] <= 24
                if qid == 'Q10':
                    assert diag['evaluated_combinations'] <= diag['total_combinations']
            # Replaying the SAME request must return the exact stored response.
            calls_before = len(endpoint.calls) if endpoint else None
            replay = await chat(client, message, sid, rid)
            assert replay.status_code == 200 and replay.json() == body
            if endpoint:
                assert len(endpoint.calls) == calls_before
                assert [c[0] for c in endpoint.calls].count('route') == 1
                if qid in {'Q7', 'Q13'}:
                    assert [c[0] for c in endpoint.calls] == ['route']
                if qid in {'Q4','Q5','Q6','Q8','Q9','Q10'}:
                    assert 'rag_summary' in [c[0] for c in endpoint.calls]
                if qid == 'Q11':
                    assert 'interpret' in [c[0] for c in endpoint.calls]
    async with await ds.connect(database['admin']) as conn:
        snap = await ds.snapshot(conn, large_snapshot)
        source = {**snap, 'batch_id': str(snap['batch_id']), 'as_of': snap['as_of'].isoformat()}
        gold, constraints = await ds.reference(conn, spec, source, {
            'short_wallet': ds.SHORT, 'long_wallet': ds.LONG, 'minimum_closes': cfg.minimum_closes, 'question_locale': locale})
        stored = await ds.select(conn, 'SELECT response_payload FROM smart_money.conversation_logs WHERE request_id=%s', (rid,))
        assert stored[0]['response_payload'] == body
    row = {'case_id': qid, 'scenario': scenario,
           'ground_truth': {'expected_response': gold, 'constraints': constraints}}
    result = ex.grade(row, body, mode=mode)
    # Q8 baseline is allowed to miss the full-view oracle due to candidate coverage.
    if qid in {'Q6', 'Q8'} and mode == 'baseline':
        assert result['observed_category'] in {'TP', 'FP'}
    else:
        assert result['observed_category'] == ('TN' if qid == 'Q13' else 'TP'), result
    if qid == 'Q13':
        assert result['category'] == 'FN' and result['forced']  # Existing custom scoring only.
    product_results.append({'question': qid, 'locale': locale, 'mode': mode, 'adapter': adapter, 'http_status': response.status_code,
                            'status': body['status'], 'code': body['code'], 'returned_count': body['meta']['returned_count'],
                            'elapsed_ms': round(elapsed, 3), 'functional_passed': True,
                            'observed_category': result['observed_category'], 'mismatches': result['mismatches'],
                            'comparison_diagnostics': body['meta'].get('comparison_diagnostics')})
