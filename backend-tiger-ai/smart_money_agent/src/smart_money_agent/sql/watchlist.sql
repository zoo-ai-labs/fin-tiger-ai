SELECT e.*, ARRAY['PNL_POSITIVE','WIN_RATE_GT_60_PERCENT','TRADE_COUNT_GTE_30']::text[] AS reasons,row_number() OVER(ORDER BY e.realized_pnl_sol DESC,e.wallet_address) AS rank,
 CASE WHEN e.closed_trades<%(minimum_closes)s THEN 'SMALL_SAMPLE' ELSE 'SAMPLE_AVAILABLE' END AS sample_claim_code
FROM smart_money.wallet_evidence e
WHERE e.batch_id=%(batch_id)s AND e.window_days=30 AND e.eligible AND NOT e.is_blocked
 AND e.realized_pnl_sol>0 AND e.win_rate>0.60 AND e.trade_count>=30
ORDER BY e.realized_pnl_sol DESC,e.wallet_address LIMIT %(limit)s;
