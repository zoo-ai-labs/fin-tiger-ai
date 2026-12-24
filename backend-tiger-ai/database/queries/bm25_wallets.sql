-- 真正BM25；与向量查询使用相同过滤条件。document_terms保留重复词频。
WITH corpus AS MATERIALIZED (
 SELECT v.wallet_address, v.document_terms, v.label_confidence
 FROM business.wallet_vectors v JOIN business.wallet_metrics m USING(batch_id,wallet_address,window_days)
 WHERE v.batch_id=%(batch_id)s AND v.window_days=%(window_days)s
 AND v.feature_version=%(feature_version)s AND v.wallet_address<>%(wallet_address)s
 AND v.trusted AND m.eligible AND v.label_confidence >= %(min_confidence)s
 AND EXISTS(SELECT 1 FROM business.wallet_labels l WHERE l.batch_id=v.batch_id
 AND l.wallet_address=v.wallet_address AND l.window_days=v.window_days
 AND l.label=%(style_label)s AND l.confidence >= %(min_confidence)s)
), stats AS (
 SELECT count(*)::numeric AS n, avg(cardinality(document_terms)) AS avgdl FROM corpus
), terms AS (
 SELECT DISTINCT unnest(%(query_terms)s::text[]) AS term
), term_df AS (
 SELECT t.term, count(c.wallet_address)::numeric AS df
 FROM terms t LEFT JOIN corpus c ON t.term=ANY(c.document_terms) GROUP BY t.term
), tf AS (
 SELECT c.wallet_address,c.label_confidence,cardinality(c.document_terms) AS dl,
        d.term,d.df,count(*)::numeric AS freq
 FROM corpus c CROSS JOIN LATERAL unnest(c.document_terms) x(term)
 JOIN term_df d ON d.term=x.term
 GROUP BY c.wallet_address,c.label_confidence,cardinality(c.document_terms),d.term,d.df
)
SELECT tf.wallet_address, tf.label_confidence,
 sum(ln(1+(s.n-tf.df+0.5)/(tf.df+0.5)) *
     tf.freq*(%(k1)s+1)/(tf.freq+%(k1)s*(1-%(b)s+%(b)s*tf.dl/NULLIF(s.avgdl,0)))) AS bm25_score
FROM tf CROSS JOIN stats s GROUP BY tf.wallet_address,tf.label_confidence
ORDER BY bm25_score DESC,tf.wallet_address LIMIT %(recall_limit)s;
