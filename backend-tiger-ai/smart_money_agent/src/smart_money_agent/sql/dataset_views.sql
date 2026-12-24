-- METRICS4_CTES
, view_vectors AS MATERIALIZED (
 SELECT p.*,subvector(metric_vector,1,2)::vector(2) AS profit_vector,
 subvector(metric_vector,3,2)::vector(2) AS activity_vector FROM profiles p
), view_distances AS MATERIALIZED (
 SELECT p.*,v.view_code,v.view_order,
 greatest(0::float8,least(2::float8,v.query_vector<=>v.target_vector)) AS view_distance
 FROM view_vectors p CROSS JOIN view_vectors t CROSS JOIN LATERAL (VALUES
 ('pnl_roi',1,p.profit_vector,t.profit_vector),
 ('win_rate_trade_count',2,p.activity_vector,t.activity_vector)
 ) v(view_code,view_order,query_vector,target_vector)
 WHERE t.wallet_address=%(wallet_address)s AND p.wallet_address<>t.wallet_address
 AND vector_norm(v.query_vector)>0 AND vector_norm(v.target_vector)>0
)
SELECT * FROM view_distances ORDER BY view_order,view_distance,wallet_address