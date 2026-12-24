-- Four-metric evidence only. Entire target + returned group must support each clause.
WITH candidates AS MATERIALIZED (
 SELECT m.*,m.batch_id::text||':'||m.wallet_address||':'||m.window_days::text AS evidence_id,
 round(m.realized_pnl_sol,2)::text AS pnl_display_text,round(m.roi*100,2)::text AS roi_percent_text,
 round(m.win_rate*100,2)::text AS win_rate_percent_text,m.closed_trades::text AS closed_trades_text
 FROM smart_money.wallet_metrics m
 WHERE m.batch_id=%(batch_id)s AND m.window_days=%(window_days)s
 AND m.wallet_address::text=ANY(%(candidate_ids)s::text[])
 AND m.eligible AND NOT m.is_blocked AND m.roi IS NOT NULL AND m.win_rate IS NOT NULL
), stats AS (
 SELECT count(*) AS n,array_agg(evidence_id ORDER BY wallet_address) AS ids,
 max(realized_pnl_sol)-min(realized_pnl_sol)<=greatest(1,greatest(abs(min(realized_pnl_sol)),abs(max(realized_pnl_sol)))*0.30) AS pnl_close,
 max(roi)-min(roi)<=0.10 AS roi_close,
 max(win_rate)-min(win_rate)<=0.10 AS win_rate_close,
 min(trade_count)>0 AND max(trade_count)<=min(trade_count)*1.30 AS trade_count_close
 FROM candidates
), winner AS (
 SELECT * FROM candidates ORDER BY realized_pnl_sol DESC,wallet_address LIMIT 1
), claims AS (
 SELECT 'PNL_CLOSE' AS claim_code,NULL::text AS value_text,ids AS evidence_ids FROM stats
 WHERE n>=2 AND pnl_close AND %(scenario)s<>'similar_rerank'
 UNION ALL SELECT 'ROI_CLOSE',NULL,ids FROM stats
 WHERE n>=2 AND roi_close AND %(scenario)s<>'similar_rerank'
 UNION ALL SELECT 'WIN_RATE_CLOSE',NULL,ids FROM stats
 WHERE n>=2 AND win_rate_close AND %(scenario)s<>'similar_rerank'
 UNION ALL SELECT 'TRADE_COUNT_CLOSE',NULL,ids FROM stats
 WHERE n>=2 AND trade_count_close AND %(scenario)s<>'similar_rerank'
 UNION ALL SELECT 'GROUP_INSUFFICIENT',NULL,ids FROM stats
 WHERE n>0 AND %(scenario)s<>'similar_rerank' AND
 (n<2 OR NOT coalesce(pnl_close,false) AND NOT coalesce(roi_close,false)
 AND NOT coalesce(win_rate_close,false) AND NOT coalesce(trade_count_close,false))
 UNION ALL SELECT CASE WHEN realized_pnl_sol>0 THEN 'WINNER_PROFIT'
 WHEN realized_pnl_sol<0 THEN 'WINNER_LOSS' ELSE 'WINNER_BREAKEVEN' END,
 pnl_display_text,ARRAY[evidence_id] FROM winner WHERE %(scenario)s='similar_rerank'
 UNION ALL SELECT 'WINNER_ROI',roi_percent_text,ARRAY[evidence_id] FROM winner
 WHERE %(scenario)s='similar_rerank' AND roi IS NOT NULL
 UNION ALL SELECT 'WINNER_SAMPLE',closed_trades_text,ARRAY[evidence_id] FROM winner
 WHERE %(scenario)s='similar_rerank'
 UNION ALL SELECT 'WINNER_WIN_RATE',win_rate_percent_text,ARRAY[evidence_id] FROM winner
 WHERE %(scenario)s='similar_rerank' AND %(rag_mode)s='optimized' AND win_rate IS NOT NULL
)
SELECT c.*, %(batch_id)s::text AS batch_id,%(window_days)s::integer AS window_days,
 s.n AS candidate_count FROM claims c CROSS JOIN stats s ORDER BY claim_code;
