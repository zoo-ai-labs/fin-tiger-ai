-- Historical win-rate ranking; no implicit PnL or minimum sample threshold.
-- The view owns win-rate arithmetic and percentage rounding. Never sort rounded display values.
SELECT e.*,row_number() OVER(ORDER BY e.win_rate DESC,e.closed_trades DESC,e.wallet_address) AS rank,
 CASE WHEN e.closed_trades<%(minimum_closes)s THEN 'SMALL_SAMPLE' ELSE 'SAMPLE_AVAILABLE' END AS sample_claim_code
FROM smart_money.wallet_evidence e
WHERE e.batch_id=%(batch_id)s AND e.window_days=%(window_days)s
 AND e.eligible AND NOT e.is_blocked AND e.win_rate IS NOT NULL AND e.closed_trades>0
 AND (%(min_pnl)s::numeric IS NULL OR e.realized_pnl_sol>=%(min_pnl)s::numeric)
 AND (%(min_win_rate)s::numeric IS NULL OR e.win_rate>=%(min_win_rate)s::numeric)
 AND (%(min_trades)s::int IS NULL OR e.trade_count>=%(min_trades)s::int)
ORDER BY e.win_rate DESC,e.closed_trades DESC,e.wallet_address LIMIT %(limit)s;
