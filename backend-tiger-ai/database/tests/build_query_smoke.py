"""将应用参数模板绑定为合成常量生成SQL测试；仅标准库，不访问网络。"""
from pathlib import Path
import re
import sys
root = Path(__file__).resolve().parents[1]
values = {
    'batch_id': "'00000000-0000-0000-0000-000000000001'::uuid",
    'window_days': '30', 'min_pnl': '0', 'min_win_rate': '0.60', 'min_trades': '30',
    'limit': '10', 'lookback_days': '7', 'min_confidence': '0.8',
    'token_address': "repeat('6',44)", 'wallet_address': "repeat('2',44)",
    'feature_version': "'behavior-v1'", 'style_label': "'short_term'", 'recall_limit':'50',
    'query_terms': "ARRAY['short_term','active']", 'k1':'1.2', 'b':'0.75',
    'vector_ranks': "jsonb_build_array(jsonb_build_object('wallet_address',repeat('3',44),'rank',1))",
    'text_ranks': "jsonb_build_array(jsonb_build_object('wallet_address',repeat('3',44),'rank',1))",
    'vector_weight':'0.7', 'text_weight':'0.3', 'rrf_constant':'60'
}
parts = ['\\set ON_ERROR_STOP on', 'BEGIN;', "SET LOCAL TIME ZONE 'UTC';", (root/'tests/fixtures.sql').read_text()]
for path in sorted((root/'queries').glob('*.sql')):
    sql = re.sub(r'^--.*$', '', path.read_text(), flags=re.M).strip().rstrip(';')
    bound = re.sub(r'%\((\w+)\)s', lambda m: values[m[1]], sql)
    parts += [f'CREATE TEMP VIEW test_{path.stem} AS {bound};', f'SELECT * FROM test_{path.stem};']
parts += [r"""
DO $$ BEGIN
 IF (SELECT roi FROM business.wallet_metrics WHERE wallet_address=repeat('2',44) AND window_days=30) <> 10 THEN RAISE EXCEPTION 'ROI calculation'; END IF;
 IF (SELECT win_rate FROM business.wallet_metrics WHERE wallet_address=repeat('2',44) AND window_days=30) <> 0.7 THEN RAISE EXCEPTION 'breakeven counted'; END IF;
 IF EXISTS(SELECT FROM business.wallet_metrics WHERE wallet_address=repeat('4',44) AND roi IS NOT NULL) THEN RAISE EXCEPTION 'zero denominator'; END IF;
 IF EXISTS(SELECT FROM business.wallet_metrics WHERE window_days=180 AND win_rate IS NOT NULL) THEN RAISE EXCEPTION 'empty sample'; END IF;
 IF (SELECT realized_pnl_sol FROM business.realized_closures) <> 1.9 THEN RAISE EXCEPTION 'PnL gas'; END IF;
 IF (SELECT count(*) FROM test_rank_wallets) <> 2 THEN RAISE EXCEPTION 'strict Q9 threshold/eligibility'; END IF;
 IF EXISTS(SELECT FROM test_rank_wallets WHERE wallet_address=repeat('3',44)) THEN RAISE EXCEPTION '60 percent must not pass'; END IF;
 IF (SELECT buying_wallets FROM test_trending_tokens) <> 2 OR (SELECT buy_amount_sol FROM test_trending_tokens) <> 30 THEN RAISE EXCEPTION 'duplicate labels or dirty trades'; END IF;
 IF (SELECT count(*) FROM test_token_buyers) <> 2 THEN RAISE EXCEPTION 'exact buyers'; END IF;
 IF (SELECT count(*) FROM test_similar_wallets) <> 1 OR (SELECT wallet_address FROM test_similar_wallets) <> repeat('3',44) THEN RAISE EXCEPTION 'prefilter failed'; END IF;
 IF (SELECT similarity FROM test_similar_wallets) <> 1 THEN RAISE EXCEPTION 'cosine normalization'; END IF;
 IF (SELECT count(*) FROM test_bm25_wallets) <> 1 OR (SELECT bm25_score FROM test_bm25_wallets) <= 0 THEN RAISE EXCEPTION 'BM25'; END IF;
 IF (SELECT count(*) FROM test_fuse_candidates) <> 1 THEN RAISE EXCEPTION 'fusion'; END IF;
 IF (SELECT count(*) FROM test_compare_groups) <> 2 THEN RAISE EXCEPTION 'window isolation'; END IF;
 IF has_table_privilege('sm_reader','business.wallet_metrics','INSERT') THEN RAISE EXCEPTION 'reader can write'; END IF;
 IF has_table_privilege('sm_reader','business.conversation_logs','SELECT') THEN RAISE EXCEPTION 'reader sees chat'; END IF;
 IF has_schema_privilege('sm_checkpoint','agent_checkpoint','CREATE') THEN RAISE EXCEPTION 'checkpoint runtime has DDL'; END IF;
 BEGIN
  INSERT INTO business.wallet_vectors(batch_id,wallet_address,window_days,feature_version,behavior_vector,features,document_terms,document_text,label_confidence,trusted)
  VALUES('00000000-0000-0000-0000-000000000001',repeat('2',44),180,'behavior-v1','[0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0]','{}','{}','',0.9,true);
  RAISE EXCEPTION 'zero vector accepted';
 EXCEPTION WHEN check_violation THEN NULL; END;
 BEGIN
  INSERT INTO business.wallets(wallet_address,first_seen_at) VALUES ('invalid-address',now());
  RAISE EXCEPTION 'invalid address accepted';
 EXCEPTION WHEN check_violation THEN NULL; END;
 BEGIN
  PERFORM 'NaN'::business.finite_amount;
  RAISE EXCEPTION 'NaN accepted';
 EXCEPTION WHEN check_violation THEN NULL; END;
END $$;
""",
"\\set batch_id '00000000-0000-0000-0000-000000000001'",
"\\set run_version 'smoke-v1'",
(root/'004_seed_evaluation.sql').read_text(),
"DO $$ BEGIN IF (SELECT jsonb_array_length(ground_truth->'items') FROM evaluation.evaluation_tasks) <> 2 THEN RAISE EXCEPTION 'eval truth'; END IF; END $$;",
"ROLLBACK;",
"SELECT 'PASS: query, metrics, filtering, privileges, constraints, evaluation seed' AS result;"]
Path(sys.argv[1]).write_text('\n'.join(parts))
