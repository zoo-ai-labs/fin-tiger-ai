-- Q2: 每个钱包仅算一次；使用 EXISTS 避免多标签 join 将金额重复累加。
WITH smart AS MATERIALIZED (
 SELECT m.wallet_address FROM business.wallet_metrics m
 WHERE m.batch_id=%(batch_id)s AND m.window_days=%(window_days)s AND m.eligible
   AND EXISTS (SELECT 1 FROM business.wallet_labels l
    WHERE l.batch_id=m.batch_id AND l.wallet_address=m.wallet_address
      AND l.window_days=m.window_days AND l.label IN ('short_term','steady')
      AND l.confidence >= %(min_confidence)s)
), buys AS MATERIALIZED (
 SELECT t.* FROM business.trades t JOIN smart USING(wallet_address)
 JOIN business.data_batches b USING(batch_id)
 WHERE t.batch_id=%(batch_id)s AND t.side='buy' AND t.quality_status='valid'
   AND t.block_time >= b.as_of - make_interval(days => %(lookback_days)s) AND t.block_time < b.as_of
), grouped AS (
 SELECT token_address, count(DISTINCT wallet_address) AS buying_wallets,
        sum(value_sol) AS buy_amount_sol
 FROM buys GROUP BY token_address
)
SELECT g.*, t.symbol, t.name, r.recent_trades
FROM grouped g JOIN business.tokens t USING(token_address)
CROSS JOIN LATERAL (
 SELECT jsonb_agg(z ORDER BY z.block_time DESC, z.trade_id) AS recent_trades
 FROM (SELECT trade_id, tx_signature, wallet_address, block_time, value_sol
       FROM buys WHERE token_address=g.token_address ORDER BY block_time DESC, trade_id LIMIT 5) z
) r
WHERE t.batch_id=%(batch_id)s AND t.risk_status='clear'
ORDER BY buying_wallets DESC, buy_amount_sol DESC, token_address LIMIT %(limit)s;
