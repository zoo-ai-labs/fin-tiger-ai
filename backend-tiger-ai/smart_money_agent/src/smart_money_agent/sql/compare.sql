WITH matched AS MATERIALIZED (
 SELECT * FROM smart_money.wallet_evidence WHERE batch_id=%(batch_id)s AND wallet_address=%(wallet_address)s
 AND window_days IN(30,180) AND NOT is_blocked
), periods AS (
 SELECT max(realized_pnl_sol) FILTER(WHERE window_days=30) short_pnl,
        max(realized_pnl_sol) FILTER(WHERE window_days=180) long_pnl,
        count(*) n FROM matched
)
SELECT e.*,CASE WHEN e.closed_trades<%(minimum_closes)s THEN 'SMALL_SAMPLE' ELSE 'SAMPLE_AVAILABLE' END AS sample_claim_code,
 CASE WHEN p.n=2 THEN 'PERIOD_COMPARISON' ELSE NULL END AS period_claim_code,
 round(p.short_pnl,2)::text AS short_pnl_text,round(p.long_pnl,2)::text AS long_pnl_text,
 round(p.short_pnl-p.long_pnl,2)::text AS period_pnl_delta_text
FROM matched e CROSS JOIN periods p ORDER BY e.window_days;
