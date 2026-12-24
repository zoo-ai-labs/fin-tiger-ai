-- Q9: original Q6 pool, original batch, original 30D. No vector join or MMR.
SELECT e.batch_id,e.wallet_address,e.window_days,e.trade_count,
 e.realized_pnl_sol::text AS pnl_sol,e.roi::text AS roi_text,e.win_rate::text AS win_rate_text,
 e.batch_id::text||':'||e.wallet_address||':'||e.window_days::text AS evidence_id,
 ARRAY['SOURCE_Q6_TOP20','PNL_POSITIVE','WIN_RATE_GT_70_PERCENT','TRADE_COUNT_GTE_2']::text[] AS reasons,
 row_number() OVER(ORDER BY e.realized_pnl_sol DESC,e.wallet_address) AS rank
FROM smart_money.wallet_metrics e
WHERE e.batch_id=%(batch_id)s AND e.window_days=30 AND e.eligible AND NOT e.is_blocked
 AND e.wallet_address::text=ANY(%(candidate_ids)s::text[])
 AND e.realized_pnl_sol>0 AND e.win_rate>0.70 AND e.trade_count>=2
ORDER BY e.realized_pnl_sol DESC,e.wallet_address LIMIT %(limit)s;
