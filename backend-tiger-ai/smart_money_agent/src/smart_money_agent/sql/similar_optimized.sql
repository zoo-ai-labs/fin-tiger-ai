-- METRICS4_CTES
-- Bounded four-metric query union; raw cosine is the sole final ordering.
-- No BM25/RRF/behavior/composite score is calculated.
, query_variants AS (
 SELECT 'profit_roi' AS query_id,t.metric_terms[1:2] AS terms FROM target t
 UNION ALL SELECT 'win_trades',t.metric_terms[3:4] FROM target t
), vector_top AS MATERIALIZED (
 SELECT wallet_address FROM candidates ORDER BY distance,wallet_address LIMIT %(candidate_limit)s
), keyword_ranked AS (
 SELECT c.wallet_address,q.query_id,row_number() OVER(PARTITION BY q.query_id ORDER BY c.wallet_address) AS r
 FROM candidates c CROSS JOIN query_variants q WHERE c.metric_terms @> q.terms
), keyword_top AS (
 SELECT * FROM keyword_ranked WHERE r<=%(candidate_limit)s
), merged AS MATERIALIZED (
 SELECT wallet_address FROM vector_top UNION SELECT wallet_address FROM keyword_top
), accepted AS MATERIALIZED (
 SELECT c.* FROM candidates c JOIN merged m USING(wallet_address)
 WHERE (1-c.distance)>=%(min_cosine_similarity)s
), final AS MATERIALIZED (
 SELECT a.*,row_number() OVER(ORDER BY distance,wallet_address) AS rank,
 (1-distance)::numeric::text AS similarity,distance::numeric::text AS cosine_distance
 FROM accepted a ORDER BY distance,wallet_address LIMIT %(limit)s
)
SELECT f.*,jsonb_build_object(
 'policy_version','metrics4-filter-v1','candidate_budget',%(candidate_limit)s,'query_count',2,
 'vector_candidates',(SELECT count(*) FROM vector_top),
 'keyword_candidates',(SELECT count(DISTINCT wallet_address) FROM keyword_top),
 'fused_candidates',(SELECT count(*) FROM merged),
 'filtered_candidates',(SELECT count(*) FROM merged)-(SELECT count(*) FROM accepted),
 'returned_count',(SELECT count(*) FROM final)
) AS retrieval_diagnostics FROM final f ORDER BY rank;
