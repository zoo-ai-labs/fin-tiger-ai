-- METRICS4_CTES
-- Legacy profit rerank preserves source members and four-metric cosine.
SELECT c.*,row_number() OVER(ORDER BY realized_pnl_sol DESC,wallet_address) AS rank,
 (1-distance)::numeric::text AS similarity
FROM candidates c WHERE wallet_address::text=ANY(%(candidate_ids)s::text[])
ORDER BY realized_pnl_sol DESC,wallet_address;
