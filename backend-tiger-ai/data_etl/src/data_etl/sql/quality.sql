SELECT jsonb_build_object(
 'metric_rows',count(*),'wallets',count(DISTINCT wallet_address),
 'eligible_rows',count(*) FILTER(WHERE eligible),
 'vector_rows',(SELECT count(*) FROM smart_money.wallet_vectors WHERE batch_id=%(batch_id)s),
 'vector_coverage',(SELECT count(*)::numeric FROM smart_money.wallet_vectors WHERE batch_id=%(batch_id)s)/NULLIF(count(*),0),
 'mock_data',bool_and(%(source)s='mock_dune')
) AS report FROM smart_money.wallet_metrics WHERE batch_id=%(batch_id)s;
