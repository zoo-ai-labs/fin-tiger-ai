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
) SELECT p.*,d.metric,d.axis,d.difference::text AS metric_difference
FROM differences d JOIN population p USING(wallet_address) ORDER BY d.axis,d.difference,p.wallet_address