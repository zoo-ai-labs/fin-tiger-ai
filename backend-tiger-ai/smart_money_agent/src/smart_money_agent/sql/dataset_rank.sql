-- Evaluation reference: direct metric rows, independently ordered from the API tool.
SELECT m.*,m.realized_pnl_sol::text AS pnl_sol,m.roi::text AS roi_text,
 m.win_rate::text AS win_rate_text,m.data_coverage::text AS coverage_text,
 round(m.win_rate*100,2)::text AS win_rate_percent_text,
 m.batch_id::text||':'||m.wallet_address||':'||m.window_days::text AS evidence_id,
 row_number() OVER(ORDER BY
   CASE WHEN %(ranking)s='win_rate' THEN m.win_rate END DESC,
   CASE WHEN %(ranking)s='win_rate' THEN m.closed_trades END DESC,
   CASE WHEN %(ranking)s<>'win_rate' THEN m.realized_pnl_sol END DESC,m.wallet_address) AS rank
FROM smart_money.wallet_metrics m
WHERE m.batch_id=%(batch_id)s AND m.window_days=%(window_days)s AND m.eligible AND NOT m.is_blocked
 AND (%(ranking)s<>'win_rate' OR (m.win_rate IS NOT NULL AND m.closed_trades>0))
 AND (%(ranking)s<>'watchlist' OR (m.realized_pnl_sol>0 AND m.win_rate>0.70 AND m.trade_count>=2))
ORDER BY rank LIMIT %(limit)s;
