SELECT m.wallet_address::text AS wallet_address,m.window_days,
 m.realized_pnl_sol::text AS pnl_sol,m.roi::text AS roi_text,m.win_rate::text AS win_rate_text,
 m.eligible,m.trade_count,m.closed_trades,m.token_count,m.data_coverage::text AS coverage_text,
 m.batch_id::text||':'||m.wallet_address||':'||m.window_days::text AS evidence_id
FROM smart_money.wallet_metrics m
WHERE m.batch_id=%(batch_id)s AND m.window_days=%(window_days)s
 AND m.wallet_address=%(wallet_address)s AND NOT m.is_blocked;
