-- Current Q9: global eligible wallets in one active 30D snapshot; no Q6 dependency.
SELECT m.batch_id,m.wallet_address,m.window_days,m.trade_count,
 m.realized_pnl_sol::text AS pnl_sol,m.roi::text AS roi_text,m.win_rate::text AS win_rate_text,
 m.batch_id::text||':'||m.wallet_address||':'||m.window_days::text AS evidence_id,
 ARRAY['CURRENT_SNAPSHOT','PNL_POSITIVE','WIN_RATE_GT_70_PERCENT','TRADE_COUNT_GTE_2']::text[] AS reasons,
 row_number() OVER(ORDER BY m.realized_pnl_sol DESC,m.wallet_address) AS rank
FROM smart_money.wallet_metrics m
WHERE m.batch_id=%(batch_id)s AND m.window_days=30 AND m.eligible AND NOT m.is_blocked
 AND m.realized_pnl_sol>0 AND m.win_rate>0.70 AND m.trade_count>=2
ORDER BY m.realized_pnl_sol DESC,m.wallet_address LIMIT %(limit)s;
