SELECT e.*,CASE WHEN e.closed_trades<%(minimum_closes)s THEN 'SMALL_SAMPLE' ELSE 'SAMPLE_AVAILABLE' END AS sample_claim_code
FROM smart_money.wallet_evidence e
WHERE e.batch_id=%(batch_id)s AND e.wallet_address=%(wallet_address)s AND e.window_days=%(window_days)s
 AND NOT e.is_blocked;
