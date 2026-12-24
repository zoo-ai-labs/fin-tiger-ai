-- Q6 v3: freeze Top20 BEFORE vector availability checks. No replacement from rank 21+.
-- Style geometry uses only standardized frequency/activity/holding axes (1..3).
WITH RECURSIVE pool AS MATERIALIZED (
 SELECT e.*,row_number() OVER(ORDER BY realized_pnl_sol DESC,wallet_address) AS pnl_rank
 FROM smart_money.wallet_evidence e
 WHERE batch_id=%(batch_id)s AND window_days=30 AND eligible AND NOT is_blocked
 ORDER BY realized_pnl_sol DESC,wallet_address LIMIT 20
), available AS MATERIALIZED (
 SELECT p.*,subvector(v.behavior_vector,1,3)::vector(3) AS style_vector,
 (p.features#>>'{vector_inputs,0}')::numeric AS frequency,
 (p.features#>>'{vector_inputs,1}')::numeric AS activity,
 (p.features#>>'{vector_inputs,2}')::numeric AS holding
 FROM pool p JOIN smart_money.wallet_vectors v USING(batch_id,wallet_address,window_days)
 WHERE v.trusted AND v.feature_version=%(feature_version)s
 AND (p.features#>>'{vector_inputs,0}') IS NOT NULL
 AND (p.features#>>'{vector_inputs,1}') IS NOT NULL
 AND (p.features#>>'{vector_inputs,2}') IS NOT NULL
), distances AS MATERIALIZED (
 SELECT a.wallet_address AS a,b.wallet_address AS b,
 (a.style_vector <-> b.style_vector)::numeric AS distance
 FROM available a CROSS JOIN available b
), pairs AS MATERIALIZED (
 SELECT a,b,coalesce(distance/NULLIF(max(distance) OVER(),0),0) AS distance FROM distances
), picked(ids,scores,step) AS (
 SELECT ARRAY[]::text[],ARRAY[]::numeric[],0
 UNION ALL
 SELECT p.ids||choice.wallet_address::text,p.scores||choice.score,p.step+1
 FROM picked p CROSS JOIN LATERAL (
   SELECT a.wallet_address,
     CASE WHEN %(rag_mode)s='optimized'
     THEN 0.5*(21-a.pnl_rank)/20.0+0.5*coalesce(d.min_distance,1)
     ELSE (21-a.pnl_rank)/20.0 END AS score
   FROM available a
   LEFT JOIN LATERAL (
     SELECT min(distance) AS min_distance FROM pairs
     WHERE pairs.a=a.wallet_address AND pairs.b::text=ANY(p.ids)
   ) d ON true
   WHERE NOT a.wallet_address::text=ANY(p.ids)
   AND (%(rag_mode)s='baseline' OR cardinality(p.ids)=0 OR d.min_distance>=0.15)
   ORDER BY score DESC,a.pnl_rank,a.wallet_address LIMIT 1
 ) choice WHERE p.step<%(limit)s
), chosen AS (
 SELECT ids,scores FROM picked ORDER BY step DESC LIMIT 1
), selected AS MATERIALIZED (
 SELECT a.*,x.ordinality AS rank,c.scores[x.ordinality]::text AS selection_score,
 -- Keep the legacy API key; explanation content is now four performance metrics only.
 'PnL为'||a.pnl_display_text||' SOL，ROI为'||
 CASE WHEN a.roi IS NULL THEN '暂无数据' ELSE a.roi_percent_text||'%%' END||
 '，胜率为'||CASE WHEN a.win_rate IS NULL THEN '暂无数据' ELSE a.win_rate_percent_text||'%%' END||
 '，交易次数为'||a.trade_count::text||'次' AS style_description,
 jsonb_build_array(
 jsonb_build_object('name','pnl_sol','value',a.pnl_sol,'unit','SOL','source','database','evidence_id',a.evidence_id),
 jsonb_build_object('name','roi','value',a.roi_text,'unit','ratio','source','database','evidence_id',a.evidence_id),
 jsonb_build_object('name','win_rate','value',a.win_rate_text,'unit','ratio','source','database','evidence_id',a.evidence_id),
 jsonb_build_object('name','trade_count','value',a.trade_count::text,'unit','count','source','database','evidence_id',a.evidence_id)
 ) AS performance_items
 FROM chosen c CROSS JOIN LATERAL unnest(c.ids) WITH ORDINALITY x(wallet,ordinality)
 JOIN available a ON a.wallet_address::text=x.wallet
), summary_stats AS (
 SELECT count(*) AS n,count(win_rate) AS win_count,count(roi) AS roi_count,
 min(win_rate) AS min_win,max(win_rate) AS max_win,
 min(realized_pnl_sol) AS min_pnl,max(realized_pnl_sol) AS max_pnl,
 min(roi) AS min_roi,max(roi) AS max_roi,min(trade_count) AS min_trades,max(trade_count) AS max_trades
 FROM selected
), leaders AS (
 SELECT t.*,
 (SELECT string_agg('钱包'||rank::text,'、' ORDER BY rank) FROM selected WHERE win_rate=t.max_win) AS win_names,
 (SELECT count(*) FROM selected WHERE win_rate=t.max_win) AS win_leaders,
 (SELECT string_agg('钱包'||rank::text,'、' ORDER BY rank) FROM selected WHERE realized_pnl_sol=t.max_pnl) AS pnl_names,
 (SELECT count(*) FROM selected WHERE realized_pnl_sol=t.max_pnl) AS pnl_leaders,
 (SELECT string_agg('钱包'||rank::text,'、' ORDER BY rank) FROM selected WHERE roi=t.max_roi) AS roi_names,
 (SELECT count(*) FROM selected WHERE roi=t.max_roi) AS roi_leaders,
 (SELECT string_agg('钱包'||rank::text,'、' ORDER BY rank) FROM selected WHERE trade_count=t.max_trades) AS trade_names,
 (SELECT count(*) FROM selected WHERE trade_count=t.max_trades) AS trade_leaders
 FROM summary_stats t
), comparison AS (
 SELECT
 CASE WHEN n<2 THEN '本次仅找到一个可用代表钱包，无法比较多个钱包的胜率和PnL'
 ELSE '所选钱包中，'||
 CASE WHEN win_count=0 THEN '胜率暂无可用数据，无法比较胜率高低'
 WHEN win_count=n AND min_win=max_win THEN '胜率均相同'
 ELSE win_names||'的胜率'||CASE WHEN win_leaders>1 THEN '并列' ELSE '' END||
 CASE WHEN win_count<n THEN '在可用数据中最高（有'||(n-win_count)::text||'个钱包缺失）' ELSE '最高' END END||'，'||
 CASE WHEN min_pnl=max_pnl THEN 'PnL均相同'
 ELSE pnl_names||'的PnL'||CASE WHEN pnl_leaders>1 THEN '并列' ELSE '' END||'最高'||
 CASE WHEN max_pnl<0 THEN '（仍为亏损）' WHEN max_pnl=0 THEN '（盈亏平衡）' ELSE '' END END
 END AS conclusion_win_pnl,
 CASE WHEN n<2 THEN '下表列出其PnL、ROI、胜率和交易次数，缺失项不作推断'
 ELSE
 CASE WHEN roi_count=0 THEN 'ROI暂无可用数据，无法比较ROI高低'
 WHEN roi_count=n AND min_roi=max_roi THEN 'ROI均相同'
 ELSE roi_names||'的ROI'||CASE WHEN roi_leaders>1 THEN '并列' ELSE '' END||
 CASE WHEN roi_count<n THEN '在可用数据中最高（有'||(n-roi_count)::text||'个钱包缺失）' ELSE '最高' END END||'，'||
 CASE WHEN min_trades=max_trades THEN '交易次数均相同'
 ELSE trade_names||'的交易次数'||CASE WHEN trade_leaders>1 THEN '并列' ELSE '' END||'最多' END||
 CASE WHEN win_count=n AND roi_count=n AND min_win=max_win AND min_pnl=max_pnl AND min_roi=max_roi AND min_trades=max_trades
 THEN '，未发现这四项指标上的差异' ELSE '' END
 END AS conclusion_roi_trades
 FROM leaders
)
SELECT s.*,c.conclusion_win_pnl,c.conclusion_roi_trades,
 c.conclusion_win_pnl||'。'||c.conclusion_roi_trades||'。' AS comparison_text,jsonb_build_object(
 'policy_version','diversity-mmr-v1','explanation_policy','win-pnl-first-two-sentences-v1',
 'pool_count',(SELECT count(*) FROM pool),
 'available_count',(SELECT count(*) FROM available),'returned_count',(SELECT count(*) FROM selected),
 'lambda','0.5','min_distance','0.15','style_axes',jsonb_build_array(1,2,3),
 'mean_pair_distance',(SELECT avg(p.distance)::text FROM pairs p
 JOIN selected a ON a.wallet_address=p.a JOIN selected b ON b.wallet_address=p.b WHERE p.a<p.b)
) AS diversity_diagnostics
FROM selected s CROSS JOIN comparison c ORDER BY s.rank;
