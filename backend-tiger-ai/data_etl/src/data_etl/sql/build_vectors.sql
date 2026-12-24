-- Storage flow: smart_money.wallet_metrics.features.vector_inputs (ordinary JSONB)
-- -> per-window SQL normalization -> smart_money.wallet_vectors.behavior_vector (pgvector vector(16)).
-- These are offline wallet BEHAVIOR features, not external/text embedding API output or vector(1536).
-- document_terms/text and batch/wallet/version metadata remain ordinary PostgreSQL columns.
-- Companion persist_scaler.sql stores fitted parameters in data_batches.quality_report.scaler.
-- Only complete nonzero vectors are inserted; available metrics remain when a vector is absent.
-- See docs/design.md#storage-boundary; no separate vector database or online embedding call is used.
-- All transformations and fitted statistics are computed in SQL, never by the LLM.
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
), scaled AS (
 SELECT r.wallet_address,r.window_days,r.idx,CASE WHEN s.sd=0 THEN 0 ELSE (r.clipped-s.mean)/s.sd END AS z
 FROM clipped r JOIN stats s USING(window_days,idx)
), vectors AS (
 SELECT wallet_address,window_days,('['||string_agg(z::text,',' ORDER BY idx)||']')::vector(16) AS v
 FROM scaled GROUP BY wallet_address,window_days HAVING count(*)=16
), docs AS (
 SELECT m.*,ARRAY['wallet']||CASE WHEN m.short_term_confidence>=0.8 THEN ARRAY['short_term','active'] ELSE ARRAY[]::text[] END
 ||CASE WHEN m.steady_confidence>=0.8 THEN ARRAY['steady','patient'] ELSE ARRAY[]::text[] END AS terms
 FROM smart_money.wallet_metrics m WHERE m.batch_id=%(batch_id)s
)
INSERT INTO smart_money.wallet_vectors(batch_id,wallet_address,window_days,feature_version,behavior_vector,document_terms,document_text,trusted)
SELECT m.batch_id,m.wallet_address,m.window_days,%(feature_version)s,l2_normalize(v.v),m.terms,array_to_string(m.terms,' '),true
FROM vectors v JOIN docs m USING(wallet_address,window_days) WHERE vector_norm(v.v)>0;
