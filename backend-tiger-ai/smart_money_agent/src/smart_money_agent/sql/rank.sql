-- 阶段6/Q1/Q2：Scope 参数绑定已发布批次与30/180天窗口，收益降序取 Top N。
-- 本模板由 Repository.query("rank_wallets") 加载，模型不生成或修改 SQL。
SELECT e.*,row_number() OVER(ORDER BY e.realized_pnl_sol DESC,e.wallet_address) AS rank,
 CASE WHEN e.closed_trades<%(minimum_closes)s THEN 'SMALL_SAMPLE' ELSE 'SAMPLE_AVAILABLE' END AS sample_claim_code
FROM smart_money.wallet_evidence e
WHERE e.batch_id=%(batch_id)s AND e.window_days=%(window_days)s
 AND e.eligible AND NOT e.is_blocked
 AND (%(min_pnl)s::numeric IS NULL OR e.realized_pnl_sol>=%(min_pnl)s::numeric)
 AND (%(min_win_rate)s::numeric IS NULL OR e.win_rate>=%(min_win_rate)s::numeric)
 AND (%(min_trades)s::int IS NULL OR e.trade_count>=%(min_trades)s::int)
ORDER BY e.realized_pnl_sol DESC,e.wallet_address LIMIT %(limit)s;
