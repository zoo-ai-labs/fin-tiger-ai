-- Q8: read only four performance metrics; no behavior features or sample-count predicates.
SELECT m.batch_id,m.wallet_address,m.window_days,m.trade_count,
 m.realized_pnl_sol::text AS pnl_sol,m.roi::text AS roi_text,m.win_rate::text AS win_rate_text,
 m.batch_id::text||':'||m.wallet_address||':'||m.window_days::text AS evidence_id,
 CASE WHEN m.realized_pnl_sol>0 THEN 'positive_with_risks'
      WHEN m.realized_pnl_sol<0 THEN 'negative' ELSE 'mixed' END AS verdict_code,
 'PROFILE_PERFORMANCE'::text AS profile_performance_code,
 'PROFILE_ACTIVITY'::text AS profile_activity_code,
 'PROFILE_CAUTION'::text AS profile_caution_code,
 '最近'||m.window_days::text||'天，该钱包已实现盈亏为'||round(m.realized_pnl_sol,2)::text||
 ' SOL，ROI'||CASE WHEN m.roi IS NULL THEN '暂无可用数据'
      ELSE '为'||round(m.roi*100,2)::text||'%%' END AS profile_performance_text,
 '该钱包胜率'||CASE WHEN m.win_rate IS NULL THEN '暂无可用数据'
      ELSE '为'||round(m.win_rate*100,2)::text||'%%' END||
 '，有效交易次数为'||m.trade_count::text||'次' AS profile_activity_text,
 CASE WHEN m.roi IS NULL AND m.win_rate IS NULL THEN 'ROI和胜率缺失，无法完整判断该钱包的交易表现，且历史表现不代表未来收益'
      WHEN m.roi IS NULL THEN 'ROI缺失，无法判断投资回报率，且历史表现不代表未来收益'
      WHEN m.win_rate IS NULL THEN '胜率缺失，无法判断交易胜率，且历史表现不代表未来收益'
      ELSE '这四项指标仅反映历史交易表现，不能据此判断未来收益或交易风格'
 END AS profile_caution_text
FROM smart_money.wallet_metrics m
WHERE m.batch_id=%(batch_id)s AND m.wallet_address=%(wallet_address)s
 AND m.window_days=%(window_days)s AND NOT m.is_blocked;
