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
, ranked_views AS MATERIALIZED (
 SELECT v.*,row_number() OVER(PARTITION BY view_code ORDER BY view_distance,wallet_address) AS view_rank
 FROM view_distances v
 WHERE %(rag_mode)s='optimized' OR wallet_address IN (
 SELECT wallet_address FROM candidates ORDER BY distance,wallet_address LIMIT %(candidate_limit)s)
), shortlist AS MATERIALIZED (
 SELECT * FROM ranked_views WHERE view_rank<=%(limit)s
), merged AS (
 SELECT wallet_address,min((view_rank-1)*2+view_order) AS priority,
 array_agg(view_code ORDER BY view_order) AS matched_views,
 jsonb_object_agg(view_code,jsonb_build_object('rank',view_rank,
 'cosine_distance',view_distance::numeric::text,'similarity',(1-view_distance)::numeric::text)) AS view_matches
 FROM shortlist GROUP BY wallet_address
), selected AS MATERIALIZED (
 SELECT p.*,m.matched_views,m.view_matches,row_number() OVER(ORDER BY m.priority,p.wallet_address) AS rank
 FROM merged m JOIN profiles p USING(wallet_address)
 ORDER BY m.priority,p.wallet_address LIMIT %(limit)s
)
SELECT s.*, '分别按PnL与ROI、胜率与交易次数两个角度检索并合并去重，匹配角度见下表，单个角度接近不代表整体表现一致' AS summary_text,
 jsonb_build_object('policy_version','dual-view-cosine-v2','rag_mode',%(rag_mode)s,
 'strategy',CASE WHEN %(rag_mode)s='optimized' THEN 'independent_view_retrieval' ELSE 'shared_four_metric_candidates' END,
 'candidate_metric_pairs',(SELECT count(*) FROM ranked_views),'query_count',2,'per_view_limit',%(limit)s,'candidate_budget',%(candidate_limit)s,
 'selection','round_robin_rank_then_view_then_address') AS comparison_diagnostics
FROM selected s ORDER BY rank
