WITH population AS MATERIALIZED (
 SELECT m.*,m.realized_pnl_sol::text AS pnl_sol,m.roi::text AS roi_text,m.win_rate::text AS win_rate_text,
 m.batch_id::text||':'||m.wallet_address||':'||m.window_days::text AS evidence_id
 FROM smart_money.wallet_metrics m
 WHERE m.batch_id=%(batch_id)s AND m.window_days=%(window_days)s AND m.eligible AND NOT m.is_blocked
), target AS (SELECT * FROM population WHERE wallet_address=%(wallet_address)s),
 differences AS MATERIALIZED (
 SELECT p.wallet_address,x.metric,x.axis,abs(x.value-x.reference) AS difference
 FROM population p CROSS JOIN target t CROSS JOIN LATERAL (VALUES
 ('pnl_sol',1,p.realized_pnl_sol::numeric,t.realized_pnl_sol::numeric),
 ('roi',2,p.roi,t.roi),('win_rate',3,p.win_rate,t.win_rate),
 ('trade_count',4,p.trade_count::numeric,t.trade_count::numeric)
 ) x(metric,axis,value,reference)
 WHERE p.wallet_address<>t.wallet_address AND x.value IS NOT NULL AND x.reference IS NOT NULL
), ranked AS (
 SELECT *,row_number() OVER(PARTITION BY metric ORDER BY difference,wallet_address) AS position FROM differences
), merged AS (
 SELECT wallet_address,min((position-1)*4+axis) AS priority,array_agg(metric ORDER BY axis) AS matched_metrics,
 jsonb_object_agg(metric,difference::text) AS metric_differences FROM ranked WHERE position<=%(per_metric_limit)s GROUP BY wallet_address
)
SELECT p.*,row_number() OVER(ORDER BY m.priority,p.wallet_address) AS rank,m.matched_metrics,m.metric_differences,
 '按PnL、ROI、胜率、交易次数分别选取绝对差最小的前'||%(per_metric_limit)s::text||'个钱包并合并去重，单项接近不代表整体最相似' AS summary_text,
 jsonb_build_object('policy_version','single-metric-absolute-v3','query_count',4,'per_metric_limit',%(per_metric_limit)s::int,'max_merged_candidates',%(limit)s::int,'rag_mode',%(rag_mode)s::text,'strategy','full_metric_scan',
 'candidate_metric_pairs',(SELECT count(*) FROM differences),'exact_result',true,
 'selection','round_robin_metric_rank_then_axis_then_address') AS comparison_diagnostics
FROM merged m JOIN population p USING(wallet_address) ORDER BY m.priority,p.wallet_address LIMIT %(limit)s
