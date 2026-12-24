-- 两路排序结果用JSON参数传回SQL；所有分数由SQL计算。候选必须重新join本地事实。
-- 输入: [{"wallet_address":"...","rank":1}]；rank>=1、地址和条数由工具Schema校验。
WITH v AS (
 SELECT * FROM jsonb_to_recordset(%(vector_ranks)s::jsonb) AS x(wallet_address text,rank integer)
), t AS (
 SELECT * FROM jsonb_to_recordset(%(text_ranks)s::jsonb) AS x(wallet_address text,rank integer)
), fused AS (
 SELECT coalesce(v.wallet_address,t.wallet_address) AS wallet_address,
 coalesce(%(vector_weight)s::numeric/(%(rrf_constant)s+v.rank),0) +
 coalesce(%(text_weight)s::numeric/(%(rrf_constant)s+t.rank),0) AS rrf_score
 FROM v FULL JOIN t USING(wallet_address)
)
SELECT f.wallet_address, f.rrf_score*(0.5+0.5*w.label_confidence) AS final_score,
 w.features,m.realized_pnl_sol,m.roi,m.win_rate,m.trade_count,w.label_confidence
FROM fused f JOIN business.wallet_vectors w USING(wallet_address)
JOIN business.wallet_metrics m USING(batch_id,wallet_address,window_days)
WHERE w.batch_id=%(batch_id)s AND w.window_days=%(window_days)s
AND w.feature_version=%(feature_version)s AND w.trusted AND m.eligible
AND w.wallet_address<>%(wallet_address)s AND w.label_confidence >= %(min_confidence)s
AND EXISTS(SELECT 1 FROM business.wallet_labels l WHERE l.batch_id=w.batch_id
AND l.wallet_address=w.wallet_address AND l.window_days=w.window_days
AND l.label=%(style_label)s AND l.confidence >= %(min_confidence)s)
ORDER BY final_score DESC,w.label_confidence DESC,f.wallet_address LIMIT %(limit)s;
