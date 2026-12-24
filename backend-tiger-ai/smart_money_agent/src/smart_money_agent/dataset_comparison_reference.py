"""Independent exhaustive SQL evidence + Python selection for Q8/Q9/Q10 gold.

Never invokes the Chatbot, Repository.query, a model, or the production selection SQL.
The versioned population normalization is deliberately shared with the application.
"""
from importlib.resources import files
from itertools import combinations
from decimal import Decimal


def query(name):
    root = files('smart_money_agent').joinpath('sql')
    return root.joinpath(name).read_text().replace('-- METRICS4_CTES', root.joinpath('metrics4_ctes.sql').read_text())


async def read(conn, name, params):
    return await (await conn.execute(query(name), params)).fetchall()


def metric_item(row):
    a = row['wallet_address']
    return {'wallet_address': a, 'explorer_url': 'https://explorer.solana.com/address/' + a,
            'pnl_sol': row['pnl_sol'], 'roi': row['roi_text'], 'win_rate': row['win_rate_text'],
            'trade_count': row['trade_count'], 'evidence_id': row['evidence_id']}


async def reference_comparison(conn, scenario, params):
    if scenario == 'similar_multi_view':
        rows = await read(conn, 'dataset_views.sql', params)
        by_view = {'pnl_roi': [], 'win_rate_trade_count': []}
        for row in rows:
            by_view[row['view_code']].append(row)
        shortlisted = [group[:params['limit']] for group in by_view.values()]
        selected = []
        for position in range(params['limit']):
            for group in shortlisted:
                if position < len(group) and group[position]['wallet_address'] not in selected:
                    selected.append(group[position]['wallet_address'])
        items = []
        lookup = {r['wallet_address']: r for r in rows}
        for rank, address in enumerate(selected[:params['limit']], 1):
            matches = {}
            for view, group in zip(by_view, shortlisted):
                for pos, row in enumerate(group, 1):
                    if row['wallet_address'] == address:
                        distance = row['view_distance']
                        matches[view] = {'rank': pos, 'cosine_distance': str(distance), 'similarity': str(1-distance)}
            items.append({**metric_item(lookup[address]), 'rank': rank,
                          'matched_views': list(matches), 'view_matches': matches})
        targets = await (await conn.execute(query('metrics4_ctes.sql') + ' SELECT * FROM target', params)).fetchall()
        if not targets:
            raise ValueError('Q8: target lacks a complete nonzero four-metric vector')
        return {'kind': 'multi_view_wallets', 'items': items, 'target': metric_item(targets[0])}, {
            'reference_selection': 'exhaustive_two_view_topk_round_robin', 'per_view_limit': params['limit']}
    if scenario == 'similar_per_metric':
        rows = await read(conn, 'dataset_metric_differences.sql', params)
        winners, merged = {}, {}
        per_metric_limit = params.get('per_metric_limit', 1)
        for row in rows:
            metric = row['metric']
            position = winners.get(metric, 0) + 1
            if position > per_metric_limit:
                continue
            winners[metric] = position
            address = row['wallet_address']
            priority = (position - 1) * 4 + row['axis']
            if address not in merged:
                merged[address] = {**metric_item(row), 'priority': priority,
                                   'matched_metrics': [], 'metric_differences': {}}
            merged[address]['priority'] = min(merged[address]['priority'], priority)
            merged[address]['matched_metrics'].append(metric)
            merged[address]['metric_differences'][metric] = row['metric_difference']
        items = sorted(merged.values(), key=lambda item: (item['priority'], item['wallet_address']))[:params['limit']]
        for rank, item in enumerate(items, 1):
            item.pop('priority')
            item['rank'] = rank
        targets = await read(conn, 'dataset_metrics.sql', params)
        if not targets or not targets[0]['eligible']:
            raise ValueError('Q9: target lacks an eligible metric record')
        return {'kind': 'metric_nearest_wallets', 'items': items, 'target': metric_item(targets[0])}, {
            'reference_selection': 'independent_four_absolute_topk_then_dedup', 'per_metric_limit': per_metric_limit}
    pool = await read(conn, 'dataset_diversity4_pool.sql', params)
    pairs = await read(conn, 'dataset_diversity4_pairs.sql', params)
    costs = {(r['a'], r['b']): Decimal(r['distance']) for r in pairs}
    best, min_distance, mean_distance = (), None, None
    for group in combinations([r['wallet_address'] for r in pool], min(params['limit'], len(pool))):
        distances = [costs[tuple(sorted(pair))] for pair in combinations(group, 2)]
        low, mean = (min(distances), sum(distances, Decimal(0))/len(distances)) if distances else (None, None)
        key = (-(low if low is not None else 0), -(mean if mean is not None else 0), group)
        if not best or key < best[0]:
            best, min_distance, mean_distance = (key, group), low, mean
    chosen = set(best[1]) if best else set()
    selected = sorted((r for r in pool if r['wallet_address'] in chosen), key=lambda r: (r['pnl_rank'], r['wallet_address']))
    items = [{**metric_item(r), 'rank': rank, 'pnl_rank': r['pnl_rank']} for rank, r in enumerate(selected, 1)]
    return {'kind': 'max_diverse_wallets', 'items': items}, {
        'reference_selection': 'exhaustive_max_min_then_mean_then_address',
        'min_pair_distance': str(min_distance) if min_distance is not None else None,
        'mean_pair_distance': str(mean_distance) if mean_distance is not None else None,
        'available_wallets': [r['wallet_address'] for r in pool]}


async def reference_representatives(conn, pool, params):
    """Independent greedy policy oracle; never calls the production selection SQL.

    One ordered gold set is shared by both modes. Profit-only baseline may fail
    this declared representative-diversity objective; actual four-metric text is
    reviewed separately. This is distinct from Q10's exact max-min objective.
    """
    pairs = await read(conn, 'dataset_diversity_mmr_pairs.sql', params)
    distance = {(r['a'], r['b']): Decimal(r['distance']) for r in pairs}
    available = [r for r in pool if r['available']]
    selected = []
    while len(selected) < params['limit']:
        candidates = []
        for row in available:
            if row['wallet_address'] in {s['wallet_address'] for s in selected}:
                continue
            nearest = min((distance[row['wallet_address'], s['wallet_address']] for s in selected), default=Decimal(1))
            if selected and nearest < Decimal('.15'):
                continue
            score = Decimal('.5') * (21-row['pnl_rank']) / 20 + Decimal('.5') * nearest
            candidates.append((score, row))
        if not candidates:
            break
        score, chosen = min(candidates, key=lambda pair: (-pair[0], pair[1]['pnl_rank'], pair[1]['wallet_address']))
        selected.append({**chosen, 'selection_score': str(score)})
    return selected
