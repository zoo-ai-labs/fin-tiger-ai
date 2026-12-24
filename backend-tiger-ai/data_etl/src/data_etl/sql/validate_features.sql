-- Cross-check upstream features against independently derived metric columns.
SELECT count(*) AS invalid_rows FROM smart_money.wallet_metrics m
WHERE batch_id=%(batch_id)s AND jsonb_typeof(features->'vector_inputs')='array' AND (
 abs((features#>>'{vector_inputs,0}')::numeric-trade_count::numeric/window_days)>0.000000001 OR
 abs((features#>>'{vector_inputs,1}')::numeric-active_days::numeric/window_days)>0.000000001 OR
 (features#>>'{vector_inputs,6}')::numeric<>token_count OR
 win_rate IS NULL OR roi IS NULL OR
 abs((features#>>'{vector_inputs,8}')::numeric-win_rate)>0.000000001 OR
 abs((features#>>'{vector_inputs,9}')::numeric-roi)>0.000000001 OR
 EXISTS(SELECT 1 FROM jsonb_array_elements_text(features->'vector_inputs') WITH ORDINALITY x(value,idx)
        WHERE (idx IN(2,8,9,12,16) AND value::numeric NOT BETWEEN 0 AND 1)
          OR (idx<>10 AND value::numeric<0)) OR
 (features#>>'{vector_inputs,14}')::numeric>ln(24) OR
 (features#>>'{vector_inputs,3}')::numeric<(features#>>'{vector_inputs,2}')::numeric OR
 (features#>>'{vector_inputs,5}')::numeric<(features#>>'{vector_inputs,4}')::numeric
);
