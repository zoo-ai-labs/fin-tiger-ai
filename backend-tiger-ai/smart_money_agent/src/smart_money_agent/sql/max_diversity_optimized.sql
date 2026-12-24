-- METRICS4_RECURSIVE_CTES
, financial_pool AS MATERIALIZED (
 SELECT m.wallet_address,row_number() OVER(ORDER BY realized_pnl_sol DESC,wallet_address) AS pnl_rank
 FROM smart_money.wallet_metrics m WHERE batch_id=%(batch_id)s AND window_days=30 AND eligible AND NOT is_blocked
 ORDER BY realized_pnl_sol DESC,wallet_address LIMIT 20
), available AS MATERIALIZED (
 SELECT p.*,f.pnl_rank FROM financial_pool f JOIN profiles p USING(wallet_address)
), size AS MATERIALIZED (
 SELECT count(*)::int AS n,least(%(limit)s::int,count(*)::int) AS k FROM available
), pairs AS MATERIALIZED (
 SELECT a.wallet_address::text AS a,b.wallet_address::text AS b,
 greatest(0::float8,least(2::float8,a.metric_vector<=>b.metric_vector))::numeric AS distance
 FROM available a JOIN available b ON a.wallet_address<b.wallet_address
), directed AS (
 SELECT a,b,distance FROM pairs UNION ALL SELECT b,a,distance FROM pairs
), nodes AS MATERIALIZED (
 SELECT p.*,row_number() OVER(ORDER BY p.wallet_address)::int AS idx,
 coalesce((SELECT jsonb_object_agg(d.b,d.distance) FROM directed d WHERE d.a=p.wallet_address::text),'{}'::jsonb) AS distance_map
 FROM available p
)
, seed_pair AS MATERIALIZED (
 SELECT * FROM pairs ORDER BY distance DESC,a,b LIMIT 1
), seed(ids,step,min_distance) AS (
 SELECT ARRAY[p.a,p.b]::text[],2,p.distance FROM seed_pair p CROSS JOIN size s WHERE s.k>=2
 UNION ALL
 SELECT g.ids||choice.wallet, g.step+1,least(g.min_distance,choice.min_distance)
 FROM seed g CROSS JOIN size s CROSS JOIN LATERAL (
 SELECT n.wallet_address::text AS wallet,d.min_distance
 FROM nodes n CROSS JOIN LATERAL (
 SELECT min((n.distance_map->>x.wallet)::numeric) AS min_distance
 FROM unnest(g.ids) x(wallet)
 ) d WHERE NOT n.wallet_address::text=ANY(g.ids)
 ORDER BY d.min_distance DESC,n.wallet_address LIMIT 1
 ) choice WHERE g.step<s.k
), threshold AS MATERIALIZED (
 -- Must be a FEASIBLE k-wallet solution, never a 3-wallet bound for a 5-wallet task.
 SELECT coalesce((SELECT min_distance FROM seed CROSS JOIN size WHERE step=k),0::numeric) AS lower_bound
)
, paths(ids,last_idx,step,min_distance,sum_distance,pair_count) AS (
 SELECT ARRAY[]::text[],0,0,2::numeric,0::numeric,0
 UNION ALL
 SELECT p.ids||n.wallet_address::text,n.idx,p.step+1,
 least(p.min_distance,coalesce(d.min_distance,2::numeric)),p.sum_distance+coalesce(d.sum_distance,0::numeric),
 p.pair_count+p.step
 FROM paths p CROSS JOIN size s JOIN nodes n ON n.idx>p.last_idx
 CROSS JOIN LATERAL (
 SELECT min((n.distance_map->>x.wallet)::numeric) AS min_distance,
 sum((n.distance_map->>x.wallet)::numeric) AS sum_distance FROM unnest(p.ids) x(wallet)
 ) d
 WHERE p.step<s.k AND s.n-n.idx>=s.k-p.step-1
 AND least(p.min_distance,coalesce(d.min_distance,2::numeric)) >= (SELECT lower_bound FROM threshold)
), combinations AS MATERIALIZED (
 SELECT p.ids,CASE WHEN pair_count=0 THEN NULL ELSE min_distance END AS min_pair_distance,
 CASE WHEN pair_count=0 THEN NULL ELSE sum_distance/pair_count END AS mean_pair_distance
 FROM paths p CROSS JOIN size s WHERE p.step=s.k AND s.k>0
), winner AS (
 SELECT * FROM combinations ORDER BY min_pair_distance DESC NULLS LAST,mean_pair_distance DESC NULLS LAST,ids LIMIT 1
), selected AS MATERIALIZED (
 SELECT a.*,row_number() OVER(ORDER BY a.pnl_rank,a.wallet_address) AS rank,w.min_pair_distance,w.mean_pair_distance
 FROM winner w JOIN available a ON a.wallet_address::text=ANY(w.ids)
)
SELECT s.*,
 '从固定30天PnL前20候选中，按四项指标标准化后的余弦距离选择最大差异组合，历史指标差异不代表未来收益或风险分散' AS summary_text,
 jsonb_build_object('policy_version','metrics4-maxmin-v3','rag_mode',%(rag_mode)s::text,
 'strategy','bounded_exact_diversity','exact_result',true,'requested_count',%(limit)s::int,
 'pool_count',(SELECT count(*) FROM financial_pool),'available_count',(SELECT count(*) FROM available),
 'pair_count',(SELECT count(*) FROM pairs),'dimensions',4,'objective','max_min_then_mean_then_address',
 'total_combinations',(SELECT CASE k WHEN 0 THEN 0 WHEN 1 THEN n WHEN 2 THEN n*(n-1)/2
 WHEN 3 THEN n*(n-1)*(n-2)/6 WHEN 4 THEN n*(n-1)*(n-2)*(n-3)/24
 ELSE n*(n-1)*(n-2)*(n-3)*(n-4)/120 END FROM size),
 'evaluated_combinations',(SELECT count(*) FROM combinations),
 'expanded_prefixes',(SELECT count(*) FROM paths),
 'pruning_lower_bound',(SELECT lower_bound::text FROM threshold),
 'min_pair_distance',s.min_pair_distance::text,'mean_pair_distance',s.mean_pair_distance::text) AS comparison_diagnostics
FROM selected s ORDER BY rank
