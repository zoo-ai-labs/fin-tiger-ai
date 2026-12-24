-- Q7/Q8：LLM 只读结构化证据；不存在的指标不从用户描述补造。
SELECT m.*, v.features, l.labels
FROM business.wallet_metrics m
LEFT JOIN business.wallet_vectors v USING(batch_id,wallet_address,window_days)
LEFT JOIN LATERAL (
 SELECT jsonb_agg(jsonb_build_object('label',label,'confidence',confidence,'evidence',evidence)) AS labels
 FROM business.wallet_labels x WHERE x.batch_id=m.batch_id AND x.wallet_address=m.wallet_address
 AND x.window_days=m.window_days
) l ON true
WHERE m.batch_id=%(batch_id)s AND m.wallet_address=%(wallet_address)s AND m.window_days=%(window_days)s;
