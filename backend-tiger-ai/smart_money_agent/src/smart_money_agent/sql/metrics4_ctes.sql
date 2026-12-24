-- performance4-log-z-cosine-v1: frozen batch/window, four metrics only.
WITH population AS MATERIALIZED (
 SELECT m.batch_id,m.wallet_address,m.window_days,m.realized_pnl_sol,m.roi,m.win_rate,
 m.trade_count,m.closed_trades,m.eligible,m.is_blocked,
 m.wallet_address::text AS wallet_text,m.realized_pnl_sol::text AS pnl_sol,
 m.roi::text AS roi_text,m.win_rate::text AS win_rate_text,
 m.batch_id::text||':'||m.wallet_address||':'||m.window_days::text AS evidence_id
 FROM smart_money.wallet_metrics m
 WHERE m.batch_id=%(batch_id)s AND m.window_days=%(window_days)s
 AND m.eligible AND NOT m.is_blocked AND m.roi IS NOT NULL AND m.win_rate IS NOT NULL
), raw_axes AS MATERIALIZED (
 SELECT p.wallet_address,x.idx,sign(x.value)*ln(1+abs(x.value)) AS value
 FROM population p CROSS JOIN LATERAL (VALUES
 (1,p.realized_pnl_sol::numeric),(2,p.roi::numeric),(3,p.win_rate::numeric),(4,p.trade_count::numeric)
 ) x(idx,value)
), bounds AS (
 SELECT idx,percentile_cont(0.01) WITHIN GROUP(ORDER BY value)::numeric AS low,
 percentile_cont(0.99) WITHIN GROUP(ORDER BY value)::numeric AS high FROM raw_axes GROUP BY idx
), clipped AS MATERIALIZED (
 SELECT r.wallet_address,r.idx,greatest(b.low,least(b.high,r.value)) AS value
 FROM raw_axes r JOIN bounds b USING(idx)
), moments AS (
 SELECT idx,avg(value) AS mean,stddev_pop(value) AS sd FROM clipped GROUP BY idx
), axes AS (
 SELECT c.wallet_address,c.idx,CASE WHEN m.sd=0 THEN 0 ELSE (c.value-m.mean)/m.sd END AS z
 FROM clipped c JOIN moments m USING(idx)
), vectors AS MATERIALIZED (
 SELECT wallet_address,('['||string_agg(z::text,',' ORDER BY idx)||']')::vector(4) AS metric_vector
 FROM axes GROUP BY wallet_address HAVING count(*)=4
), profiles AS MATERIALIZED (
 SELECT p.*,v.metric_vector,ARRAY[
 CASE WHEN p.realized_pnl_sol>0 THEN 'pnl_positive' WHEN p.realized_pnl_sol<0 THEN 'pnl_negative' ELSE 'pnl_flat' END,
 CASE WHEN p.roi>=0.1 THEN 'roi_high' WHEN p.roi>=0 THEN 'roi_nonnegative' ELSE 'roi_negative' END,
 CASE WHEN p.win_rate>=0.6 THEN 'win_high' WHEN p.win_rate>=0.4 THEN 'win_middle' ELSE 'win_low' END,
 CASE WHEN p.trade_count>=30 THEN 'trades_many' ELSE 'trades_few' END
 ]::text[] AS metric_terms
 FROM population p JOIN vectors v USING(wallet_address) WHERE vector_norm(v.metric_vector)>0
), target AS MATERIALIZED (
 SELECT * FROM profiles WHERE wallet_address=%(wallet_address)s
), candidates AS MATERIALIZED (
 SELECT p.*,greatest(0::float8,least(2::float8,p.metric_vector<=>t.metric_vector)) AS distance
 FROM profiles p CROSS JOIN target t WHERE p.wallet_address<>%(wallet_address)s
)
