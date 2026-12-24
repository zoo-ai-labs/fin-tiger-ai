-- METRICS4_CTES
, financial_pool AS MATERIALIZED (
 SELECT m.wallet_address,row_number() OVER(ORDER BY realized_pnl_sol DESC,wallet_address) AS pnl_rank
 FROM smart_money.wallet_metrics m WHERE batch_id=%(batch_id)s AND window_days=30 AND eligible AND NOT is_blocked
 ORDER BY realized_pnl_sol DESC,wallet_address LIMIT 20
), available AS MATERIALIZED (
 SELECT p.*,f.pnl_rank FROM financial_pool f JOIN profiles p USING(wallet_address)
), pairs AS MATERIALIZED (
 SELECT a.wallet_address AS a,b.wallet_address AS b,
 greatest(0::float8,least(2::float8,a.metric_vector<=>b.metric_vector)) AS distance
 FROM available a JOIN available b ON a.wallet_address<b.wallet_address
)
SELECT a,b,distance::numeric::text AS distance FROM pairs ORDER BY a,b