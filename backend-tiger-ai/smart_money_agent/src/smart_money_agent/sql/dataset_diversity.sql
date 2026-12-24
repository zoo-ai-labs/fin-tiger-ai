-- Freeze original profit Top20 before availability; expose four financial metrics.
WITH profit_pool AS (
 SELECT m.*,row_number() OVER(ORDER BY realized_pnl_sol DESC,wallet_address) AS pnl_rank
 FROM smart_money.wallet_metrics m
 WHERE m.batch_id=%(batch_id)s AND m.window_days=30 AND m.eligible AND NOT m.is_blocked
 ORDER BY realized_pnl_sol DESC,wallet_address LIMIT 20
), availability AS (
 SELECT p.*,EXISTS(
   SELECT 1 FROM smart_money.wallet_vectors v
   WHERE v.batch_id=p.batch_id AND v.wallet_address=p.wallet_address AND v.window_days=30
    AND v.trusted AND v.feature_version=%(feature_version)s
    AND (p.features#>>'{vector_inputs,0}') IS NOT NULL
    AND (p.features#>>'{vector_inputs,1}') IS NOT NULL
    AND (p.features#>>'{vector_inputs,2}') IS NOT NULL
 ) AS available FROM profit_pool p
)
SELECT a.wallet_address::text AS wallet_address,a.pnl_rank,a.available,a.trade_count,
 a.realized_pnl_sol::text AS pnl_sol,a.roi::text AS roi_text,a.win_rate::text AS win_rate_text,
 round(a.roi*100,2)::text AS roi_percent,round(a.win_rate*100,2)::text AS win_rate_percent,
 ((21-a.pnl_rank)/20.0)::text AS selection_score,
 a.batch_id::text||':'||a.wallet_address||':30' AS evidence_id
FROM availability a ORDER BY pnl_rank;
