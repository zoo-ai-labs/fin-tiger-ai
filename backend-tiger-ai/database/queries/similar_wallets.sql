-- Q4/Q5：严格先元数据过滤，再 exact KNN；目标向量从本地同版本快照读取。
WITH target AS MATERIALIZED (
 SELECT v.* FROM business.wallet_vectors v JOIN business.wallet_metrics m
 USING(batch_id,wallet_address,window_days)
 WHERE v.batch_id=%(batch_id)s AND v.wallet_address=%(wallet_address)s
 AND v.window_days=%(window_days)s AND v.feature_version=%(feature_version)s
 AND v.trusted AND m.eligible
), candidates AS MATERIALIZED (
 SELECT v.* FROM business.wallet_vectors v JOIN business.wallet_metrics m
 USING(batch_id,wallet_address,window_days)
 WHERE v.batch_id=%(batch_id)s AND v.window_days=%(window_days)s
 AND v.feature_version=%(feature_version)s AND v.wallet_address<>%(wallet_address)s
 AND v.trusted AND m.eligible AND v.label_confidence >= %(min_confidence)s
 AND EXISTS(SELECT 1 FROM business.wallet_labels l WHERE l.batch_id=v.batch_id
 AND l.wallet_address=v.wallet_address AND l.window_days=v.window_days
 AND l.label=%(style_label)s AND l.confidence >= %(min_confidence)s)
)
SELECT c.wallet_address, c.behavior_vector <=> t.behavior_vector AS cosine_distance,
       greatest(0,least(1,1-(c.behavior_vector <=> t.behavior_vector)/2)) AS similarity,
       c.features, c.label_confidence, c.document_terms,
       m.realized_pnl_sol,m.roi,m.win_rate,m.trade_count
FROM candidates c CROSS JOIN target t JOIN business.wallet_metrics m
 ON m.batch_id=c.batch_id AND m.wallet_address=c.wallet_address AND m.window_days=c.window_days
ORDER BY cosine_distance,c.wallet_address LIMIT %(recall_limit)s;
