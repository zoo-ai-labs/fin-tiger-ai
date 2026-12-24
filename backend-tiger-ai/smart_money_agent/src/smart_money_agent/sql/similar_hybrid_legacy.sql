-- HISTORICAL REFERENCE ONLY: not registered or executed by the baseline Repository.
-- Future optimized mode requires its own design, tests and evaluation.
-- Storage: wallet_vectors.behavior_vector is the only pgvector column (16D behavior features).
-- Metrics/evidence and document_terms are ordinary PostgreSQL data in this same database.
-- <=> computes exact cosine distances over filtered candidates; BM25 and RRF are SQL expressions.
-- The current schema creates no HNSW/IVFFlat index; vector_terms is an ordinary text[] GIN index.
-- No connection to a separate vector service or to ai-auto-audit knowledge tables is involved.
-- See docs/design.md#storage-boundary. This current query uses explicit smart_money.* schema names.
-- 阶段5/Q4/Q5：先限定批次、窗口、版本、可信标签并排除目标，再对候选做双路召回。
WITH target AS MATERIALIZED (
 SELECT v.*,m.features AS target_features FROM smart_money.wallet_vectors v JOIN smart_money.wallet_metrics m USING(batch_id,wallet_address,window_days)
 WHERE v.batch_id=%(batch_id)s AND v.window_days=%(window_days)s
 AND v.wallet_address=%(wallet_address)s AND v.feature_version=%(feature_version)s AND v.trusted
), candidates AS MATERIALIZED (
 SELECT e.*,v.behavior_vector,v.document_terms,
        CASE WHEN %(style)s='short_term' THEN e.short_term_confidence ELSE e.steady_confidence END AS label_confidence,
        v.behavior_vector<=>t.behavior_vector AS distance
 FROM smart_money.wallet_evidence e JOIN smart_money.wallet_vectors v USING(batch_id,wallet_address,window_days)
 CROSS JOIN target t
 WHERE e.batch_id=%(batch_id)s AND e.window_days=%(window_days)s
 AND e.wallet_address<>%(wallet_address)s AND e.eligible AND NOT e.is_blocked AND v.trusted
 AND v.feature_version=%(feature_version)s
 AND CASE WHEN %(style)s='short_term' THEN e.short_term_confidence ELSE e.steady_confidence END>=0.8
-- BM25 的词频/文档统计只基于已过滤候选，避免先召回再放宽查询范围。
), terms AS (SELECT DISTINCT unnest(document_terms) AS term FROM target),
 stats AS (SELECT count(*)::numeric AS n,avg(cardinality(document_terms)) AS avgdl FROM candidates),
 df AS (SELECT q.term,count(*)::numeric AS df FROM candidates c CROSS JOIN terms q WHERE q.term=ANY(c.document_terms) GROUP BY q.term),
 bm25 AS (
 SELECT c.wallet_address,
  sum(ln(1+(s.n-d.df+0.5)/(d.df+0.5))*
   (tf.freq*(1.2+1))/(tf.freq+1.2*(1-0.75+0.75*cardinality(c.document_terms)/NULLIF(s.avgdl,0)))) AS score
 FROM candidates c CROSS JOIN stats s CROSS JOIN terms q JOIN df d ON d.term=q.term
 CROSS JOIN LATERAL (SELECT count(*)::numeric AS freq FROM unnest(c.document_terms) w WHERE w=q.term) tf
 WHERE tf.freq>0 GROUP BY c.wallet_address
-- 向量距离与 BM25 各取前50，RRF 融合后按标签置信度加权；同分以地址稳定排序。
), vr AS (
 SELECT wallet_address,row_number() OVER(ORDER BY distance,wallet_address) AS r FROM candidates
 ORDER BY distance,wallet_address LIMIT 50
), br AS (
 SELECT wallet_address,row_number() OVER(ORDER BY score DESC,wallet_address) AS r FROM bm25
 ORDER BY score DESC,wallet_address LIMIT 50
), fused AS (
 SELECT c.*,(coalesce(1.0/(60+vr.r),0)+coalesce(1.0/(60+br.r),0))*(0.5+0.5*c.label_confidence) AS fusion
 FROM candidates c LEFT JOIN vr USING(wallet_address) LEFT JOIN br USING(wallet_address)
 WHERE vr.r IS NOT NULL OR br.r IS NOT NULL
)
-- 相似度与共同特征均由 SQL 计算；上层只渲染，不要求 LLM 再推测。
SELECT f.*,row_number() OVER(ORDER BY fusion DESC,wallet_address) AS rank,
 greatest(0,least(1,1-distance/2))::numeric::text AS similarity,
 distance::numeric::text AS cosine_distance,fusion::text AS final_score,
 CASE WHEN f.closed_trades<%(minimum_closes)s THEN 'SMALL_SAMPLE' ELSE 'SAMPLE_AVAILABLE' END AS sample_claim_code,
 coalesce((SELECT jsonb_agg(item) FROM jsonb_array_elements(f.feature_items) item
            WHERE item->>'name' IN ('daily_trade_frequency','median_holding','token_diversity')
 AND abs((item->>'value')::numeric-((SELECT target_features->'vector_inputs' FROM target)->> CASE item->>'name' WHEN 'daily_trade_frequency' THEN 0 WHEN 'median_holding' THEN 2 ELSE 6 END)::numeric)
 <= greatest(1,abs(((SELECT target_features->'vector_inputs' FROM target)->> CASE item->>'name' WHEN 'daily_trade_frequency' THEN 0 WHEN 'median_holding' THEN 2 ELSE 6 END)::numeric)*0.30)),'[]'::jsonb) AS common_features
FROM fused f ORDER BY fusion DESC,wallet_address LIMIT %(limit)s;
