-- 仅供隔离测试库；全部是合成账本，不代表任何真实钱包收益。
INSERT INTO business.data_batches(batch_id,as_of,source_watermark,source_executions,metric_version,feature_version,status,published_at)
VALUES ('00000000-0000-0000-0000-000000000001','2026-10-28T00:00:00Z','2026-10-28T00:00:00Z','[]','metric-v1','behavior-v1','published',now());
INSERT INTO business.active_snapshot(batch_id) VALUES('00000000-0000-0000-0000-000000000001');
INSERT INTO business.wallets(wallet_address,first_seen_at)
SELECT repeat(n::text,44),'2026-01-01Z'::timestamptz FROM generate_series(2,5) n;
INSERT INTO business.tokens(batch_id,token_address,symbol,name,decimals,risk_status,source_updated_at)
VALUES('00000000-0000-0000-0000-000000000001',repeat('6',44),'TEST','Synthetic test token',9,'clear',now());
INSERT INTO business.wallet_metrics(batch_id,wallet_address,window_days,realized_pnl_sol,invested_capital_sol,winning_closes,losing_closes,breakeven_closes,trade_count,token_count,active_days,data_coverage,eligible)
VALUES
('00000000-0000-0000-0000-000000000001',repeat('2',44),30,100,10,7,3,1,30,3,10,1,true),
('00000000-0000-0000-0000-000000000001',repeat('3',44),30,50,100,6,4,0,30,3,10,1,true),
('00000000-0000-0000-0000-000000000001',repeat('4',44),30,2,0,2,1,0,30,3,10,1,true),
('00000000-0000-0000-0000-000000000001',repeat('5',44),30,999,10,9,1,0,30,3,10,1,false),
('00000000-0000-0000-0000-000000000001',repeat('2',44),180,0,0,0,0,1,1,1,1,1,true);
INSERT INTO business.wallet_labels(batch_id,wallet_address,label,window_days,confidence,evidence,label_version,source_updated_at)
SELECT batch_id,wallet_address,CASE WHEN window_days=180 THEN 'steady' ELSE 'short_term' END,window_days,0.9,'[]','labels-v1',now()
FROM business.wallet_metrics;
-- 同一钱包多标签，Q2/Q6不能因join重复统计金额。
INSERT INTO business.wallet_labels(batch_id,wallet_address,label,window_days,confidence,evidence,label_version,source_updated_at)
VALUES('00000000-0000-0000-0000-000000000001',repeat('2',44),'steady',30,0.9,'[]','labels-v1',now());
INSERT INTO business.wallet_vectors(batch_id,wallet_address,window_days,feature_version,behavior_vector,features,document_terms,document_text,label_confidence,trusted)
SELECT batch_id,wallet_address,window_days,'behavior-v1',
 CASE WHEN wallet_address=repeat('4',44) THEN '[0,1,0,0,0,0,0,0,0,0,0,0,0,0,0,0]'::vector
 ELSE '[1,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0]'::vector END,
 '{}',ARRAY['short_term','active','active'],'short_term active',0.9,wallet_address<>repeat('4',44)
FROM business.wallet_metrics WHERE window_days=30;
INSERT INTO business.trades(batch_id,trade_id,tx_signature,instruction_index,wallet_address,token_address,side,block_time,quantity,value_sol,allocated_gas_sol,quality_status,source_execution_id)
VALUES
('00000000-0000-0000-0000-000000000001','buy1','synthetic1',0,repeat('2',44),repeat('6',44),'buy','2026-10-27Z',1,10,0.01,'valid','fixture'),
('00000000-0000-0000-0000-000000000001','buy2','synthetic2',0,repeat('3',44),repeat('6',44),'buy','2026-10-27Z',1,20,0.01,'valid','fixture'),
('00000000-0000-0000-0000-000000000001','badbuy','synthetic3',0,repeat('2',44),repeat('6',44),'buy','2026-10-27Z',1,999,0.01,'quarantined','fixture'),
('00000000-0000-0000-0000-000000000001','sell1','synthetic4',0,repeat('2',44),repeat('6',44),'sell','2026-10-27Z',1,12,0.05,'valid','fixture');
INSERT INTO business.realized_closures(batch_id,sell_trade_id,cost_basis_sol,proceeds_sol,gas_sol,holding_seconds,source_lots)
VALUES('00000000-0000-0000-0000-000000000001','sell1',10,12,0.1,3600,'[]');
-- 聚合指标为独立查询fixture，不声称由上述少量交易完整聚合而来。
