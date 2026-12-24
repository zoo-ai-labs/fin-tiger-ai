-- psycopg 参数绑定；Q1/Q9，值由 API Schema 校验，排序字段固定。
SELECT wallet_address, realized_pnl_sol, roi, win_rate, trade_count, closed_trades,
       token_count, data_coverage, window_days
FROM business.wallet_metrics
WHERE batch_id = %(batch_id)s AND window_days = %(window_days)s AND eligible
  AND (%(min_pnl)s::numeric IS NULL OR realized_pnl_sol > %(min_pnl)s)
  AND (%(min_win_rate)s::numeric IS NULL OR win_rate > %(min_win_rate)s)
  AND trade_count >= %(min_trades)s
ORDER BY realized_pnl_sol DESC, wallet_address
LIMIT %(limit)s;
