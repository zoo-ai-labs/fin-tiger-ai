-- Freeze the independently fitted 30D/180D winsorization and z-score parameters.
WITH raw AS (
 SELECT m.wallet_address,m.window_days,x.ordinality AS idx,
        sign(x.value::numeric)*ln(1+abs(x.value::numeric)) AS value
 FROM smart_money.wallet_metrics m CROSS JOIN LATERAL jsonb_array_elements_text(
 CASE WHEN jsonb_typeof(m.features->'vector_inputs')='array' THEN m.features->'vector_inputs' ELSE '[]'::jsonb END)
 WITH ORDINALITY AS x(value,ordinality)
 WHERE m.batch_id=%(batch_id)s AND m.eligible AND NOT m.is_blocked
), bounds AS (
 SELECT window_days,idx,percentile_cont(0.01) WITHIN GROUP(ORDER BY value)::numeric AS low,
 percentile_cont(0.99) WITHIN GROUP(ORDER BY value)::numeric AS high FROM raw GROUP BY window_days,idx
), clipped AS (
 SELECT r.*,greatest(b.low,least(b.high,r.value)) AS clipped FROM raw r JOIN bounds b USING(window_days,idx)
), stats AS (
 SELECT window_days,idx,avg(clipped) mean,stddev_pop(clipped) sd FROM clipped GROUP BY window_days,idx
)
UPDATE smart_money.data_batches SET quality_report=jsonb_build_object('scaler',
 (SELECT jsonb_agg(jsonb_build_object('window_days',s.window_days,'axis',s.idx,'mean',s.mean::text,'stddev',s.sd::text,
 'low',b.low::text,'high',b.high::text) ORDER BY s.window_days,s.idx) FROM stats s JOIN bounds b USING(window_days,idx)))
WHERE batch_id=%(batch_id)s;
