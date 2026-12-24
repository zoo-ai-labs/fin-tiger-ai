-- Independent frozen Top20 evidence for the declared representative-selection oracle.
WITH pool AS MATERIALIZED (
 SELECT m.* FROM smart_money.wallet_metrics m
 WHERE batch_id=%(batch_id)s AND window_days=30 AND eligible AND NOT is_blocked
 ORDER BY realized_pnl_sol DESC,wallet_address LIMIT 20
), available AS MATERIALIZED (
 SELECT p.wallet_address,subvector(v.behavior_vector,1,3)::vector(3) AS point
 FROM pool p JOIN smart_money.wallet_vectors v USING(batch_id,wallet_address,window_days)
 WHERE v.trusted AND v.feature_version=%(feature_version)s
 AND (p.features#>>'{vector_inputs,0}') IS NOT NULL
 AND (p.features#>>'{vector_inputs,1}') IS NOT NULL
 AND (p.features#>>'{vector_inputs,2}') IS NOT NULL
), raw AS (
 SELECT a.wallet_address::text AS a,b.wallet_address::text AS b,(a.point<->b.point)::numeric AS distance
 FROM available a CROSS JOIN available b
)
SELECT a,b,coalesce(distance/NULLIF(max(distance) OVER(),0),0)::text AS distance FROM raw ORDER BY a,b;
