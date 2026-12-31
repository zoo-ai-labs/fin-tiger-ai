"""Thirteen-question v2 dataset creation, corruption checks and isolation from business writes."""
# ruff: noqa: F811
from unittest.mock import AsyncMock
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from smart_money_agent import dataset_cli as ds
from smart_money_agent.evaluation import Case
from smart_money_agent.responses import ChatResponse


def options(wallets):
    return {"short": wallets[0], "long": wallets[1]}


async def count_version(database, version):
    async with await ds.connect(database['admin']) as conn:
        return (await ds.select(conn, 'SELECT count(*) AS n FROM smart_money.eval_dataset WHERE dataset_version=%s', (version,)))[0]['n']


async def business_counts(database):
    async with await ds.connect(database['admin']) as conn:
        return (await ds.select(conn, """SELECT
          (SELECT count(*) FROM smart_money.wallet_metrics) AS metrics,
          (SELECT count(*) FROM smart_money.wallet_vectors) AS vectors,
          (SELECT count(*) FROM smart_money.data_batches) AS batches,
          (SELECT batch_id::text FROM smart_money.active_snapshot) AS active,
          (SELECT count(*) FROM smart_money.chat_sessions) AS sessions,
          (SELECT count(*) FROM smart_money.conversation_logs) AS conversations,
          (SELECT count(*) FROM smart_money.application_logs) AS logs,
          (SELECT count(*) FROM smart_money.eval_runs) AS runs,
          (SELECT count(*) FROM smart_money.eval_results) AS results,
          (SELECT count(*) FROM smart_money.eval_summaries) AS summaries"""))[0]


def test_canonical_questions_and_counts():
    defs = ds.definitions(locale='zh')
    assert [s[0] for s in defs] == [f'Q{i}' for i in range(1, 14)]
    assert [s[4] for s in defs[:5]] == [8, 8, 3, 2, 5]
    assert ds.SHORT in defs[3][-1] and ds.LONG in defs[4][-1] and ds.LONG in defs[10][-1]
    assert 'Q6' not in defs[11][-1]
    assert defs[12][-1] == '今天上海天气怎么样？'


async def test_preview_build_repeat_export_and_no_business_writes(database, wallets, monkeypatch):
    import httpx
    monkeypatch.setattr(httpx, 'AsyncClient', lambda *a, **k: (_ for _ in ()).throw(AssertionError('No HTTP allowed')))
    version = 'ten-' + uuid4().hex
    before = await business_counts(database)
    preview = await ds.preview(database['role']('eval'), version, **options(wallets))
    assert preview['case_count'] == 13 and await count_version(database, version) == 0
    built = await ds.build(database['role']('eval'), version, **options(wallets))
    assert built['operation'] == 'inserted' and await count_version(database, version) == 13
    again = await ds.build(database['role']('eval'), version, **options(wallets))
    assert again['operation'] == 'unchanged'
    exported = await ds.export(database['role']('eval'), version)
    assert exported['dataset_hash'] == preview['dataset_hash'] == again['dataset_hash']
    assert await business_counts(database) == before
    for row in exported['cases']:
        Case.model_validate(row['test_case'])
        ChatResponse.model_validate(row['ground_truth']['expected_response'])
        assert row['ground_truth']['manual_review']['status'] == 'pending'
    by_id = {r['case_id']:r['ground_truth'] for r in exported['cases']}
    assert [by_id[f'Q{i}']['expected_response']['meta']['requested_count'] for i in range(1,6)] == [8,8,3,2,5]
    assert by_id['Q4']['expected_response']['data']['target']['wallet_address'] == wallets[0]
    assert all(r['wallet_address'] != wallets[0] for r in by_id['Q4']['expected_response']['data']['items'])
    assert by_id['Q6']['constraints']['reference_selection'] == 'mmr_greedy_unique_ordered_gold_v2'
    assert len(by_id['Q6']['constraints']['original_top20']) <= 20
    assert by_id['Q12']['expected_response']['meta']['source_request_id'] is None
    from smart_money_agent.i18n import UNKNOWN_EN
    assert by_id['Q13']['expected_response']['message'] == (
        UNKNOWN_EN if by_id['Q13']['builder_config'].get('question_locale') == 'en' else ds.UNKNOWN
    )
    assert {r['case_id'] for r in exported['cases'] if r['ground_truth']['judgement']=='manual'} == {'Q7','Q13'}
    report = await ds.validate(database['role']('eval'), version, require_fresh=True)
    assert report['automatic_valid'], report
    assert report['manual_case_ids'] == ['Q7','Q13'] and not report['human_review_complete']
    assert any(c['name'].startswith('Q1:raw_metrics:') for c in report['checks'])


@pytest.mark.parametrize('fault', ['pnl', 'missing', 'order', 'window', 'target', 'manual_review', 'source'])
async def test_validate_detects_corrupted_gold(database, wallets, fault):
    version = 'corrupt-' + uuid4().hex
    built = await ds.build(database['role']('eval'), version, **options(wallets))
    qid = 'Q4' if fault == 'target' else 'Q1'
    truth = next(r['ground_truth'] for r in built['cases'] if r['case_id']==qid)
    data = truth['expected_response']['data']
    if fault=='pnl':
        data['items'][0]['pnl_sol']='-999'
    elif fault=='missing':
        data['items'][0].pop('win_rate')
    elif fault=='order':
        data['items'].reverse()
    elif fault=='window':
        truth['expected_response']['meta']['window_days']=180
    elif fault=='target':
        data['items'][0]['wallet_address']=data['target']['wallet_address']
    elif fault=='manual_review':
        truth['manual_review']['status']='approved'
    else:
        truth['source']['source_hash']='changed'
    async with await ds.connect(database['admin']) as conn:
        await conn.execute('UPDATE smart_money.eval_dataset SET ground_truth=%s WHERE dataset_version=%s AND case_id=%s', (Jsonb(truth),version,qid))
    report=await ds.validate(database['role']('eval'),version)
    assert not report['automatic_valid']
    assert any(not c['passed'] for c in report['checks'])
    if fault in {'pnl','missing'}:
        assert any(not c['passed'] and ':raw_metrics:' in c['name'] for c in report['checks'])


async def test_changed_version_content_and_missing_target_do_not_overwrite(database, wallets):
    version='immutable-'+uuid4().hex
    built=await ds.build(database['role']('eval'),version,**options(wallets))
    with pytest.raises(ValueError,match='frozen'):
        await ds.build(database['role']('eval'),version,short=wallets[1],long=wallets[1])
    assert (await ds.export(database['role']('eval'),version))['dataset_hash']==built['dataset_hash']
    missing='missing-'+uuid4().hex
    with pytest.raises(ValueError,match='target'):
        await ds.build(database['role']('eval'),missing,short=wallets[0],long='11111111111111111111111111111111')
    assert await count_version(database,missing)==0


async def test_missing_rows_and_unknown_version_fail_validation(database, wallets):
    version='partial-'+uuid4().hex
    assert not (await ds.validate(database['role']('eval'),version))['automatic_valid']
    await ds.build(database['role']('eval'),version,**options(wallets))
    async with await ds.connect(database['admin']) as conn:
        await conn.execute('DELETE FROM smart_money.eval_dataset WHERE dataset_version=%s AND case_id=%s',(version,'Q10'))
    report=await ds.validate(database['role']('eval'),version)
    assert report['case_count']==12 and not report['automatic_valid']
    with pytest.raises(ValueError,match='incomplete'):
        await ds.build(database['role']('eval'),version,**options(wallets))


async def test_active_pointer_change_is_detected_without_modifying_old_gold(database, wallets, monkeypatch):
    version='pin-'+uuid4().hex
    await ds.build(database['role']('eval'),version,**options(wallets))
    original=ds.snapshot
    async def changed_pointer(conn, batch_id=None):
        row=await original(conn,batch_id)
        return {**row,'batch_text':str(uuid4())} if batch_id is None else row
    monkeypatch.setattr(ds,'snapshot',changed_pointer)
    assert not (await ds.validate(database['role']('eval'),version))['automatic_valid']
    assert (await ds.validate(database['role']('eval'),version,require_active=False))['automatic_valid']


async def test_late_insert_error_rolls_back_all_ten_rows(database, wallets):
    version='rollback-'+uuid4().hex
    async with await ds.connect(database['admin']) as conn:
        await conn.execute("""CREATE FUNCTION smart_money.dataset_rollback_probe() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN IF NEW.dataset_version LIKE 'rollback-%' AND NEW.case_id='Q8' THEN RAISE EXCEPTION 'injected'; END IF; RETURN NEW; END $$""")
        await conn.execute('CREATE TRIGGER dataset_rollback_probe BEFORE INSERT ON smart_money.eval_dataset FOR EACH ROW EXECUTE FUNCTION smart_money.dataset_rollback_probe()')
        try:
            with pytest.raises(psycopg.errors.RaiseException):
                await ds.build(database['role']('eval'),version,**options(wallets))
            assert await count_version(database,version)==0
        finally:
            await conn.execute('DROP TRIGGER dataset_rollback_probe ON smart_money.eval_dataset')
            await conn.execute('DROP FUNCTION smart_money.dataset_rollback_probe()')


def test_cli_does_not_print_database_credentials(monkeypatch,capsys):
    monkeypatch.setattr('sys.argv',['dataset_cli','preview','--dataset-version','test'])
    monkeypatch.setattr(ds,'resolve_dsn',lambda path:'unused')
    monkeypatch.setattr(ds,'preview',AsyncMock(side_effect=psycopg.OperationalError('password=must-not-print')))
    with pytest.raises(SystemExit) as exc:
        ds.main()
    assert exc.value.code==2
    assert 'must-not-print' not in capsys.readouterr().out


def test_env_dsn_precedence(tmp_path,monkeypatch):
    env=tmp_path/'eval.env'
    env.write_text('AGENT_SESSION_DSN=owner-dsn\nEVAL_DATABASE_DSN=eval-dsn\n')
    monkeypatch.delenv('EVAL_DATABASE_DSN',raising=False)
    assert ds.resolve_dsn(env)=='eval-dsn'
    monkeypatch.setenv('EVAL_DATABASE_DSN','env-dsn')
    assert ds.resolve_dsn(env)=='env-dsn'


async def test_raw_oracle_detects_a_bug_shared_by_builder_and_regenerator(database, wallets, monkeypatch):
    original=ds.metrics
    def wrong_metrics(row):
        return {**original(row),'pnl_sol':'123456789'}
    monkeypatch.setattr(ds,'metrics',wrong_metrics)
    version='bad-oracle-'+uuid4().hex
    await ds.build(database['role']('eval'),version,**options(wallets))
    report=await ds.validate(database['role']('eval'),version)
    assert all(c['passed'] for c in report['checks'] if c['name'].endswith(':frozen_reference'))
    assert not report['automatic_valid']
    assert any(not c['passed'] for c in report['checks'] if ':raw_metrics:' in c['name'])




async def test_concurrent_same_version_build_is_idempotent(database, wallets):
    import asyncio
    version='concurrent-'+uuid4().hex
    results=await asyncio.gather(*[ds.build(database['role']('eval'),version,**options(wallets)) for _ in range(2)])
    assert sorted(r['operation'] for r in results)==['inserted','unchanged']
    assert await count_version(database,version)==13


async def test_revoked_snapshot_is_not_valid_gold(database, wallets):
    version='revoke-'+uuid4().hex
    await ds.build(database['role']('eval'),version,**options(wallets))
    async with await ds.connect(database['admin']) as conn:
        await conn.execute('UPDATE smart_money.data_batches SET revoked=true WHERE batch_id=%s',(database['batch'],))
    try:
        assert not (await ds.validate(database['role']('eval'),version))['automatic_valid']
    finally:
        async with await ds.connect(database['admin']) as conn:
            await conn.execute('UPDATE smart_money.data_batches SET revoked=false WHERE batch_id=%s',(database['batch'],))




async def test_stale_preview_hash_cannot_write_any_rows(database, wallets):
    version='preview-guard-'+uuid4().hex
    with pytest.raises(ValueError,match='Preview differs'):
        await ds.build(database['role']('eval'),version,expected_hash='stale-preview',**options(wallets))
    assert await count_version(database,version)==0


async def test_independent_order_oracle_detects_shared_rank_query_bug(database, wallets, monkeypatch):
    original=ds.sql_text
    def wrong_order(name):
        query=original(name)
        return query.replace('ORDER BY rank LIMIT','ORDER BY rank DESC LIMIT') if name=='dataset_rank.sql' else query
    monkeypatch.setattr(ds,'sql_text',wrong_order)
    version='bad-ranking-'+uuid4().hex
    await ds.build(database['role']('eval'),version,**options(wallets))
    report=await ds.validate(database['role']('eval'),version)
    assert all(c['passed'] for c in report['checks'] if c['name'].endswith(':frozen_reference'))
    assert all(c['passed'] for c in report['checks'] if ':raw_metrics:' in c['name'])
    assert not report['automatic_valid']
    assert any(not c['passed'] for c in report['checks'] if c['name'].endswith(':independent_rank'))
