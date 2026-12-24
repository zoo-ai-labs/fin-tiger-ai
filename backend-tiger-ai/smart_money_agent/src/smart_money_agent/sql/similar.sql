-- METRICS4_CTES
-- Exact four-metric cosine baseline: no behavior features or composite scoring.
SELECT c.*,row_number() OVER(ORDER BY distance,wallet_address) AS rank,
 (1-distance)::numeric::text AS similarity,distance::numeric::text AS cosine_distance
FROM candidates c ORDER BY distance,wallet_address LIMIT %(limit)s;
