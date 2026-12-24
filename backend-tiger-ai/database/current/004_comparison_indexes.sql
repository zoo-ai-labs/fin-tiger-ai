-- Optional additive indexes for Q9 optimized structured retrieval.
-- Apply with the database owner; repeatable, no wallet facts/gold/run changes.
-- Standard CREATE INDEX can block writes; schedule in a maintenance window.
BEGIN;
CREATE INDEX IF NOT EXISTS metrics_neighbor_pnl
 ON smart_money.wallet_metrics(batch_id,window_days,realized_pnl_sol,wallet_address)
 WHERE eligible AND NOT is_blocked AND realized_pnl_sol IS NOT NULL;
CREATE INDEX IF NOT EXISTS metrics_neighbor_roi
 ON smart_money.wallet_metrics(batch_id,window_days,roi,wallet_address)
 WHERE eligible AND NOT is_blocked AND roi IS NOT NULL;
CREATE INDEX IF NOT EXISTS metrics_neighbor_win_rate
 ON smart_money.wallet_metrics(batch_id,window_days,win_rate,wallet_address)
 WHERE eligible AND NOT is_blocked AND win_rate IS NOT NULL;
CREATE INDEX IF NOT EXISTS metrics_neighbor_trades
 ON smart_money.wallet_metrics(batch_id,window_days,trade_count,wallet_address)
 WHERE eligible AND NOT is_blocked AND trade_count IS NOT NULL;
COMMIT;
