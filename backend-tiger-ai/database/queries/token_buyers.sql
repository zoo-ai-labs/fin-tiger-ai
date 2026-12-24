-- Q6 是确定性的 token -> 买入钱包 join，不应以近似向量漏掉真实买家。
WITH buyers AS (
  SELECT t.wallet_address, sum(t.value_sol) AS buy_amount_sol, count(*) AS buy_count
  FROM business.trades t JOIN business.data_batches b USING (batch_id)
  WHERE t.batch_id = %(batch_id)s AND t.token_address = %(token_address)s
    AND t.side = 'buy' AND t.quality_status = 'valid'
    AND t.block_time >= b.as_of - make_interval(days => %(lookback_days)s)
    AND t.block_time < b.as_of
  GROUP BY t.wallet_address
)
SELECT b.*, m.realized_pnl_sol, m.roi, m.win_rate, m.trade_count
FROM buyers b JOIN business.wallet_metrics m USING (wallet_address)
WHERE m.batch_id = %(batch_id)s AND m.window_days = %(window_days)s AND m.eligible
  AND EXISTS (SELECT 1 FROM business.wallet_labels l
    WHERE l.batch_id=m.batch_id AND l.wallet_address=m.wallet_address
      AND l.window_days=m.window_days AND l.label IN ('short_term','steady')
      AND l.confidence >= %(min_confidence)s)
ORDER BY b.buy_amount_sol DESC, b.wallet_address LIMIT %(limit)s;
