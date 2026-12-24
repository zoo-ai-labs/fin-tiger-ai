"""Q8-Q10: authorized SQL evidence, constrained model wording, four displayed metrics."""
import hashlib
from pydantic import ValidationError
from smart_money_agent.errors import ModelFailure, PlanRejected
from smart_money_agent.observability import observe
from smart_money_agent.rag import RagSummary, validate_summary


async def summarize_comparison(ctx):
    rows, scope = ctx.rows, ctx.scope
    if (not rows or len(rows) > scope.limit
            or len({r['wallet_address'] for r in rows}) != len(rows)
            or [r['rank'] for r in rows] != list(range(1, len(rows) + 1))):
        raise PlanRejected('COMPARISON_MEMBERS_INVALID')
    for row in rows:
        if str(row['batch_id']) != scope.batch_id or row['window_days'] != 30:
            raise PlanRejected('COMPARISON_SCOPE_INVALID')
        if row['wallet_address'] == scope.wallet_address:
            raise PlanRejected('COMPARISON_TARGET_INCLUDED')
        if scope.scenario == 'max_diverse_wallets' and not 1 <= row['pnl_rank'] <= 20:
            raise PlanRejected('COMPARISON_POOL_INVALID')
    if len({r['summary_text'] for r in rows}) != 1:
        raise PlanRejected('COMPARISON_SUMMARY_INVALID')
    fid = 'C_' + hashlib.sha256(scope.request_id.encode()).hexdigest()[:24]
    catalog = {fid: {'claim_id': fid, 'code': 'COMPARISON_METHOD', 'text': rows[0]['summary_text'],
                     'evidence_ids': [r['evidence_id'] for r in rows + ctx.target_rows]}}
    payload = {'scenario': scope.scenario, 'claims': list(catalog.values()),
               'response_schema': RagSummary.model_json_schema()}
    for attempt in range(ctx.settings.json_retries + 1):
        try:
            with observe('comparison.generate', as_type='chain'):
                raw = await ctx.model.json('rag_summary', payload, ctx.deadline)
            ctx.analysis = validate_summary(raw, catalog, scope)
            return {'phase': 'validated', 'json_retry_count': attempt, 'error_code': None}
        except (ValidationError, PlanRejected, ValueError):
            payload = {**payload, 'validation_error': 'INVALID_COMPARISON_EVIDENCE'}
        except ModelFailure as exc:
            if not exc.repairable or attempt == ctx.settings.json_retries:
                ctx.fallback_code = exc.code
                return {'phase': 'validated', 'error_code': exc.code}
    ctx.fallback_code = 'LLM_INVALID_JSON'
    return {'phase': 'validated', 'error_code': ctx.fallback_code}
