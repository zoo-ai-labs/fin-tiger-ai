-- psql -v batch_id=<已发布UUID> -v run_version=<回归版本> -f 此脚本
-- 在隔离评测库/受控eval角色执行；不调用LLM，SQL生成Q9真值。
-- 参数未提供会报错；无有效快照生成0条，runner应检查插入数=1。
WITH target AS (
 SELECT * FROM business.data_batches WHERE batch_id=:'batch_id'::uuid AND status='published'
), expected AS (
 SELECT m.wallet_address,m.realized_pnl_sol::text AS pnl_sol,m.roi::text AS roi,
        m.win_rate::text AS win_rate,m.trade_count
 FROM business.wallet_metrics m JOIN target USING(batch_id)
 WHERE m.window_days=30 AND m.eligible AND m.realized_pnl_sol>0
 AND m.win_rate>0.60 AND m.trade_count>=30
 ORDER BY m.realized_pnl_sol DESC,m.wallet_address LIMIT 10
)
INSERT INTO evaluation.evaluation_tasks
(suite_version,case_id,run_version,app_version,prompt_version,model_versions,
 metric_version,feature_version,batch_id,test_case,ground_truth)
SELECT 'suite-v1','q9-profitable-30d',:'run_version','pending','pending','{}',
 metric_version,feature_version,batch_id,
 jsonb_build_object('turns',jsonb_build_array(jsonb_build_object('message',
 '帮我挑10个近30天盈利、胜率 > 60%、交易≥30次的高手，做成观察清单')),
 'intent','rank_query','scenario','watchlist'),
 jsonb_build_object('items',coalesce((SELECT jsonb_agg(e ORDER BY e.pnl_sol::numeric DESC,e.wallet_address) FROM expected e),'[]'::jsonb))
FROM target;
