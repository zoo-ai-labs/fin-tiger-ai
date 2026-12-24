-- Exact TopK for each scalar metric; at most 2*K boundary candidates per axis.
WITH target AS MATERIALIZED (
 SELECT * FROM smart_money.wallet_metrics WHERE batch_id=%(batch_id)s AND window_days=%(window_days)s
 AND wallet_address=%(wallet_address)s AND eligible AND NOT is_blocked
), probes AS MATERIALIZED (
SELECT 'pnl_sol'::text AS metric,1 AS axis,t.realized_pnl_sol::numeric AS reference,n.wallet_address,n.value
 FROM target t CROSS JOIN LATERAL (
(SELECT n.wallet_address,n.realized_pnl_sol::numeric AS value
 FROM smart_money.wallet_metrics n
 WHERE n.batch_id=%(batch_id)s AND n.window_days=%(window_days)s AND n.eligible AND NOT n.is_blocked
 AND n.realized_pnl_sol IS NOT NULL AND n.wallet_address<>%(wallet_address)s AND n.realized_pnl_sol<=t.realized_pnl_sol
 ORDER BY n.realized_pnl_sol DESC,n.wallet_address LIMIT %(per_metric_limit)s)
 UNION
(SELECT n.wallet_address,n.realized_pnl_sol::numeric AS value
 FROM smart_money.wallet_metrics n
 WHERE n.batch_id=%(batch_id)s AND n.window_days=%(window_days)s AND n.eligible AND NOT n.is_blocked
 AND n.realized_pnl_sol IS NOT NULL AND n.wallet_address<>%(wallet_address)s AND n.realized_pnl_sol>=t.realized_pnl_sol
 ORDER BY n.realized_pnl_sol ASC,n.wallet_address LIMIT %(per_metric_limit)s)
 ) n WHERE t.realized_pnl_sol IS NOT NULL
 UNION ALL
SELECT 'roi'::text AS metric,2 AS axis,t.roi::numeric AS reference,n.wallet_address,n.value
 FROM target t CROSS JOIN LATERAL (
(SELECT n.wallet_address,n.roi::numeric AS value
 FROM smart_money.wallet_metrics n
 WHERE n.batch_id=%(batch_id)s AND n.window_days=%(window_days)s AND n.eligible AND NOT n.is_blocked
 AND n.roi IS NOT NULL AND n.wallet_address<>%(wallet_address)s AND n.roi<=t.roi
 ORDER BY n.roi DESC,n.wallet_address LIMIT %(per_metric_limit)s)
 UNION
(SELECT n.wallet_address,n.roi::numeric AS value
 FROM smart_money.wallet_metrics n
 WHERE n.batch_id=%(batch_id)s AND n.window_days=%(window_days)s AND n.eligible AND NOT n.is_blocked
 AND n.roi IS NOT NULL AND n.wallet_address<>%(wallet_address)s AND n.roi>=t.roi
 ORDER BY n.roi ASC,n.wallet_address LIMIT %(per_metric_limit)s)
 ) n WHERE t.roi IS NOT NULL
 UNION ALL
SELECT 'win_rate'::text AS metric,3 AS axis,t.win_rate::numeric AS reference,n.wallet_address,n.value
 FROM target t CROSS JOIN LATERAL (
(SELECT n.wallet_address,n.win_rate::numeric AS value
 FROM smart_money.wallet_metrics n
 WHERE n.batch_id=%(batch_id)s AND n.window_days=%(window_days)s AND n.eligible AND NOT n.is_blocked
 AND n.win_rate IS NOT NULL AND n.wallet_address<>%(wallet_address)s AND n.win_rate<=t.win_rate
 ORDER BY n.win_rate DESC,n.wallet_address LIMIT %(per_metric_limit)s)
 UNION
(SELECT n.wallet_address,n.win_rate::numeric AS value
 FROM smart_money.wallet_metrics n
 WHERE n.batch_id=%(batch_id)s AND n.window_days=%(window_days)s AND n.eligible AND NOT n.is_blocked
 AND n.win_rate IS NOT NULL AND n.wallet_address<>%(wallet_address)s AND n.win_rate>=t.win_rate
 ORDER BY n.win_rate ASC,n.wallet_address LIMIT %(per_metric_limit)s)
 ) n WHERE t.win_rate IS NOT NULL
 UNION ALL
SELECT 'trade_count'::text AS metric,4 AS axis,t.trade_count::numeric AS reference,n.wallet_address,n.value
 FROM target t CROSS JOIN LATERAL (
(SELECT n.wallet_address,n.trade_count::numeric AS value
 FROM smart_money.wallet_metrics n
 WHERE n.batch_id=%(batch_id)s AND n.window_days=%(window_days)s AND n.eligible AND NOT n.is_blocked
 AND n.trade_count IS NOT NULL AND n.wallet_address<>%(wallet_address)s AND n.trade_count<=t.trade_count
 ORDER BY n.trade_count DESC,n.wallet_address LIMIT %(per_metric_limit)s)
 UNION
(SELECT n.wallet_address,n.trade_count::numeric AS value
 FROM smart_money.wallet_metrics n
 WHERE n.batch_id=%(batch_id)s AND n.window_days=%(window_days)s AND n.eligible AND NOT n.is_blocked
 AND n.trade_count IS NOT NULL AND n.wallet_address<>%(wallet_address)s AND n.trade_count>=t.trade_count
 ORDER BY n.trade_count ASC,n.wallet_address LIMIT %(per_metric_limit)s)
 ) n WHERE t.trade_count IS NOT NULL
), ranked AS (
 SELECT *,abs(value-reference) AS difference,
 row_number() OVER(PARTITION BY metric ORDER BY abs(value-reference),wallet_address) AS position FROM probes
), merged AS (
 SELECT wallet_address,min((position-1)*4+axis) AS priority,array_agg(metric ORDER BY axis) AS matched_metrics,
 jsonb_object_agg(metric,difference::text) AS metric_differences FROM ranked
 WHERE position<=%(per_metric_limit)s GROUP BY wallet_address
)
SELECT m.*,m.realized_pnl_sol::text AS pnl_sol,m.roi::text AS roi_text,m.win_rate::text AS win_rate_text,
 m.batch_id::text||':'||m.wallet_address||':'||m.window_days::text AS evidence_id,
 row_number() OVER(ORDER BY x.priority,m.wallet_address) AS rank,x.matched_metrics,x.metric_differences,
 '按PnL、ROI、胜率、交易次数分别选取绝对差最小的前'||%(per_metric_limit)s::text||'个钱包并合并去重，单项接近不代表整体最相似' AS summary_text,
 jsonb_build_object('policy_version','single-metric-absolute-v3','rag_mode',%(rag_mode)s::text,
 'strategy','metric_boundary_retrieval','query_count',4,'per_metric_limit',%(per_metric_limit)s::int,
 'max_merged_candidates',%(limit)s::int,'max_boundary_probes',8*%(per_metric_limit)s::int,
 'candidate_metric_pairs',(SELECT count(*) FROM probes),'exact_result',true,
 'selection','round_robin_metric_rank_then_axis_then_address') AS comparison_diagnostics
FROM merged x JOIN smart_money.wallet_metrics m ON m.batch_id=%(batch_id)s AND m.window_days=%(window_days)s
 AND m.wallet_address=x.wallet_address ORDER BY x.priority,m.wallet_address LIMIT %(limit)s
