-- Q3: 每组独立窗口；聚合胜率/ROI 用分子分母比，不能平均比率。
WITH members AS (
 SELECT l.label,m.* FROM business.wallet_metrics m JOIN business.wallet_labels l
 USING(batch_id,wallet_address,window_days)
 WHERE m.batch_id=%(batch_id)s AND m.eligible AND l.confidence >= %(min_confidence)s
   AND ((l.label='short_term' AND m.window_days=30) OR (l.label='steady' AND m.window_days=180))
)
SELECT label, window_days, count(*) AS wallet_count,
 sum(realized_pnl_sol) AS pnl_sol,
 sum(realized_pnl_sol)/NULLIF(sum(invested_capital_sol),0) AS roi,
 sum(winning_closes)::numeric/NULLIF(sum(winning_closes+losing_closes),0) AS win_rate,
 sum(trade_count) AS trade_count,
 percentile_cont(0.5) WITHIN GROUP (ORDER BY daily_pnl_stddev_sol) AS median_daily_pnl_stddev_sol,
 percentile_cont(0.5) WITHIN GROUP (ORDER BY realized_max_drawdown_sol) AS median_realized_drawdown_sol,
 count(daily_pnl_stddev_sol) AS stability_sample_count
FROM members GROUP BY label,window_days ORDER BY window_days;
